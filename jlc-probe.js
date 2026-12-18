/**
 * jlc-probe.js — browser-console instrumentation for jlcpcb.com
 *
 * PURPOSE
 *   JLCPCB exposes no public API for "my parts inventory", but the website itself
 *   loads that data through internal JSON endpoints. This script records every
 *   fetch/XHR call the page makes, then ranks the responses that look like a
 *   parts list (LCSC codes "C123456" + stock/price/MOQ-like fields), so you can
 *   discover which endpoint serves (a) your inventory and (b) the catalogue.
 *
 * USAGE
 *   1. Log in on jlcpcb.com, open DevTools > Console (type "allow pasting" if asked).
 *   2. Paste this whole file, then navigate to "My Parts Inventory" (SPA navigation,
 *      do NOT hard-reload: a reload destroys the hook). Then open a catalogue search.
 *   3. Run:  JLC.candidates()      -> ranked list of interesting calls
 *            JLC.show(id)          -> detail of one call
 *            JLC.rows(id)          -> flattened part rows (console.table)
 *            JLC.paginate(id)      -> replays the call page by page (read-only, throttled)
 *            JLC.valuation(rows)   -> stock value (qty x unit price)
 *            JLC.replay(id, {find:'C105637', replace:'C25804'}) -> re-query the catalogue
 *            JLC.download(rows,'csv'|'json', 'name') -> save a file
 *            JLC.export()          -> dump all captured calls (secrets redacted)
 *
 * SAFETY / SCOPE
 *   - Runs only in your own logged-in session, on your own data.
 *   - Replays reuse the page's own request shape; they are throttled (800 ms) and
 *     refuse to replay anything whose URL looks like a write operation
 *     (delete/remove/update/save/submit/pay/order/add...) unless force:true.
 *   - Auth headers/cookies are redacted from exports, never printed.
 *   - Unofficial endpoints can change or be rate-limited; check JLCPCB's terms
 *     before automating at scale. Keep volumes small.
 */
(() => {
  if (window.JLC) { console.warn('[JLC] already installed; reload the page to reinstall.'); return; }

  // ---------- configuration ----------
  const MAX_BODY = 3_000_000;           // cap stored response text (chars)
  const THROTTLE_MS = 800;              // delay between replayed requests
  const PART_CODE = /^C\d{3,9}$/;       // LCSC / JLC part number
  const QTY_KEYS = /(stock|qty|quantity|count|inventory|num)/i;
  const PRICE_KEYS = /(price|cost|amount)/i;
  const MOQ_KEYS = /(moq|min.?(order|buy|qty|quantity)|minimum)/i;
  const WRITE_URL = /(delete|remove|update|save|submit|pay|order|add|create|cancel|edit|set|bind|login|logout)/i;
  const SECRET_HEADER = /^(authorization|cookie|x-?xsrf|x-?csrf|secretkey|token|x-jlc.*token)/i;
  // Sample values from the user's own stock, used as a "this is the inventory" hint.
  const hints = { codes: ['C105637'], qtys: [175] };

  const calls = [];
  let seq = 0;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---------- analysis helpers ----------
  /** Finds arrays of objects that look like part rows. Returns [{path, rows}]. */
  function findPartArrays(node, path = '$', out = [], depth = 0) {
    if (depth > 8 || node === null || typeof node !== 'object') return out;
    if (Array.isArray(node)) {
      const objs = node.filter((x) => x && typeof x === 'object' && !Array.isArray(x));
      if (objs.length && objs.length >= node.length * 0.5) {
        const withCode = objs.filter((o) => Object.values(o).some((v) => typeof v === 'string' && PART_CODE.test(v)));
        if (withCode.length >= Math.max(1, objs.length * 0.5)) out.push({ path, rows: objs });
      }
      node.slice(0, 50).forEach((x, i) => findPartArrays(x, `${path}[${i}]`, out, depth + 1));
    } else {
      for (const [k, v] of Object.entries(node)) findPartArrays(v, `${path}.${k}`, out, depth + 1);
    }
    return out;
  }

  /** Scores a recorded call: higher = more likely a parts list worth studying. */
  function score(c) {
    if (!c.json) return { score: 0, notes: [] };
    const notes = [];
    let s = 0;
    const arrays = findPartArrays(c.json);
    if (arrays.length) {
      s += 10; notes.push(`${arrays[0].rows.length} part rows at ${arrays[0].path}`);
      const keys = new Set(arrays[0].rows.flatMap((r) => Object.keys(r)));
      const has = (re) => [...keys].some((k) => re.test(k));
      if (has(QTY_KEYS)) { s += 4; notes.push('qty-like field'); }
      if (has(PRICE_KEYS)) { s += 4; notes.push('price-like field'); }
      if (has(MOQ_KEYS)) { s += 2; notes.push('moq-like field'); }
    }
    const txt = c.text || '';
    if (hints.codes.some((code) => txt.includes(code))) { s += 8; notes.push('contains your sample part code'); }
    if (/inventory|stock|warehouse|mypart|my-part/i.test(c.url)) { s += 3; notes.push('URL mentions inventory/stock'); }
    return { score: s, notes };
  }

  const redactHeaders = (h) =>
    Object.fromEntries(Object.entries(h || {}).map(([k, v]) => [k, SECRET_HEADER.test(k) ? '<redacted>' : v]));

  function record(entry) {
    entry.id = ++seq;
    calls.push(entry);
    return entry;
  }

  async function finish(entry, status, text) {
    entry.status = status;
    entry.text = (text || '').slice(0, MAX_BODY);
    try { entry.json = JSON.parse(entry.text); } catch { /* not JSON, fine */ }
    entry.ms = Math.round(performance.now() - entry.t0);
  }

  // ---------- fetch hook ----------
  const origFetch = window.fetch;
  window.fetch = async function (input, init = {}) {
    const req = input instanceof Request ? input : null;
    const entry = record({
      kind: 'fetch',
      method: (init.method || req?.method || 'GET').toUpperCase(),
      url: new URL(req ? req.url : String(input), location.href).href,
      reqHeaders: Object.fromEntries(new Headers(init.headers || req?.headers || {}).entries()),
      body: typeof init.body === 'string' ? init.body : null,
      t0: performance.now(),
    });
    const res = await origFetch.apply(this, arguments);
    // Clone so the page can still consume its own copy of the body.
    res.clone().text().then((t) => finish(entry, res.status, t)).catch(() => {});
    return res;
  };

  // ---------- XHR hook ----------
  const XO = XMLHttpRequest.prototype;
  const { open, send, setRequestHeader } = XO;
  XO.open = function (method, url) {
    this.__jlc = { kind: 'xhr', method: String(method).toUpperCase(), url: new URL(url, location.href).href, reqHeaders: {}, body: null };
    return open.apply(this, arguments);
  };
  XO.setRequestHeader = function (k, v) {
    if (this.__jlc) this.__jlc.reqHeaders[k.toLowerCase()] = v;
    return setRequestHeader.apply(this, arguments);
  };
  XO.send = function (body) {
    if (this.__jlc) {
      const entry = record({ ...this.__jlc, body: typeof body === 'string' ? body : null, t0: performance.now() });
      this.addEventListener('loadend', () => {
        const t = this.responseType === '' || this.responseType === 'text' ? this.responseText : '';
        finish(entry, this.status, t);
      });
    }
    return send.apply(this, arguments);
  };

  // ---------- public API ----------
  const brief = (c) => ({
    id: c.id, method: c.method, status: c.status, ms: c.ms,
    url: c.url.length > 110 ? c.url.slice(0, 107) + '...' : c.url,
  });

  /** Replays a captured call, optionally substituting text in URL/body. */
  async function replay(id, opts = {}) {
    const c = calls.find((x) => x.id === id);
    if (!c) throw new Error(`No call #${id}`);
    if (WRITE_URL.test(new URL(c.url).pathname) && !opts.force)
      throw new Error('URL looks like a write operation; pass {force:true} if you are sure it is read-only.');
    const sub = (s) => (s && opts.find ? s.split(opts.find).join(opts.replace) : s);
    const url = opts.url || sub(c.url);
    const body = opts.body !== undefined ? opts.body : sub(c.body);
    const res = await origFetch(url, {
      method: c.method, credentials: 'include', body: c.method === 'GET' ? undefined : body,
      headers: opts.headers || c.reqHeaders,
    });
    const text = await res.text();
    let json; try { json = JSON.parse(text); } catch { /* ignore */ }
    return { status: res.status, url, body, text, json };
  }

  /** Detects the paging parameter (in URL query or JSON body) of a captured call. */
  function pagingInfo(c) {
    const re = /^(pageNum|pageNo|pageIndex|currentPage|page|pn|current)$/i;
    const sizeRe = /^(pageSize|size|limit|perPage|ps)$/i;
    const u = new URL(c.url);
    for (const [k] of u.searchParams) if (re.test(k)) return { where: 'url', key: k, sizeKey: [...u.searchParams.keys()].find((x) => sizeRe.test(x)) };
    try {
      const b = JSON.parse(c.body || 'null');
      if (b && typeof b === 'object') {
        const k = Object.keys(b).find((x) => re.test(x));
        if (k) return { where: 'body', key: k, sizeKey: Object.keys(b).find((x) => sizeRe.test(x)) };
      }
    } catch { /* body not JSON */ }
    return null;
  }

  /** Replays a list call page after page until empty. Returns all rows. */
  async function paginate(id, { maxPages = 50, pageSize } = {}) {
    const c = calls.find((x) => x.id === id);
    const p = c && pagingInfo(c);
    if (!p) throw new Error('No paging parameter detected; replay manually with JLC.replay.');
    const all = [];
    for (let page = 1; page <= maxPages; page++) {
      let url = c.url, body = c.body;
      if (p.where === 'url') {
        const u = new URL(c.url); u.searchParams.set(p.key, page);
        if (pageSize && p.sizeKey) u.searchParams.set(p.sizeKey, pageSize);
        url = u.href;
      } else {
        const b = JSON.parse(c.body); b[p.key] = page;
        if (pageSize && p.sizeKey) b[p.sizeKey] = pageSize;
        body = JSON.stringify(b);
      }
      const r = await replay(id, { url, body });
      const arr = r.json ? findPartArrays(r.json)[0] : null;
      if (!arr || !arr.rows.length) break;
      all.push(...arr.rows);
      console.log(`[JLC] page ${page}: +${arr.rows.length} (total ${all.length})`);
      await sleep(THROTTLE_MS);
    }
    return all;
  }

  /** Guesses qty and unit-price fields, sums the stock value. Override keys if wrong. */
  function valuation(rows, { qtyKey, priceKey } = {}) {
    const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))];
    qtyKey ||= keys.find((k) => QTY_KEYS.test(k) && rows.some((r) => typeof r[k] === 'number'));
    priceKey ||= keys.find((k) => PRICE_KEYS.test(k) && rows.some((r) => !isNaN(parseFloat(r[k]))));
    if (!qtyKey || !priceKey) { console.warn('[JLC] could not guess keys. Candidates:', keys); return { qtyKey, priceKey }; }
    const total = rows.reduce((s, r) => s + (Number(r[qtyKey]) || 0) * (parseFloat(r[priceKey]) || 0), 0);
    console.log(`[JLC] value = sum(${qtyKey} x ${priceKey}) = ${total.toFixed(2)} over ${rows.length} lines`);
    return { qtyKey, priceKey, total };
  }

  function download(rows, format = 'json', name = 'jlc') {
    let data, type;
    if (format === 'csv') {
      const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))];
      const esc = (v) => `"${String(v ?? (typeof v === 'object' ? JSON.stringify(v) : '')).replace(/"/g, '""')}"`;
      data = [keys.join(','), ...rows.map((r) => keys.map((k) => esc(typeof r[k] === 'object' ? JSON.stringify(r[k]) : r[k])).join(','))].join('\n');
      type = 'text/csv';
    } else { data = JSON.stringify(rows, null, 2); type = 'application/json'; }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([data], { type }));
    a.download = `${name}.${format}`; a.click();
  }

  window.JLC = {
    calls,
    /** Compact list of everything captured so far. */
    list: () => console.table(calls.map(brief)),
    /** Ranked list of calls that look like parts lists. */
    candidates() {
      const r = calls.map((c) => ({ ...brief(c), ...score(c) })).filter((x) => x.score > 0).sort((a, b) => b.score - a.score);
      console.table(r.map((x) => ({ ...x, notes: x.notes.join('; ') })));
      return r;
    },
    /** Full detail of one call (headers redacted). */
    show(id) {
      const c = calls.find((x) => x.id === id);
      console.log({ ...brief(c), reqHeaders: redactHeaders(c.reqHeaders), body: c.body });
      console.log(c.json ?? c.text);
      return c;
    },
    /** Flattened part rows of one call. */
    rows(id) {
      const c = calls.find((x) => x.id === id);
      const a = c?.json && findPartArrays(c.json)[0];
      if (!a) { console.warn('[JLC] no part array found'); return []; }
      console.table(a.rows.slice(0, 30));
      return a.rows;
    },
    /** Past network URLs seen before the hook was installed (URLs only, no bodies). */
    pastUrls: () => performance.getEntriesByType('resource')
      .filter((e) => ['fetch', 'xmlhttprequest'].includes(e.initiatorType)).map((e) => e.name),
    replay, paginate, valuation, download,
    /** Dump everything captured, secrets redacted, as a JSON file for offline study. */
    export() {
      const safe = calls.map(({ t0, ...c }) => ({ ...c, reqHeaders: redactHeaders(c.reqHeaders), text: undefined, sample: (c.text || '').slice(0, 20000) }));
      download(safe, 'json', 'jlc-capture');
    },
    /** Change the sample part code / quantity used to spot your inventory call. */
    hint(codes, qtys) { hints.codes = [].concat(codes); hints.qtys = [].concat(qtys || []); },
  };
  console.log('[JLC] hook installed. Browse to your inventory / a catalogue search, then run JLC.candidates()');
})();
