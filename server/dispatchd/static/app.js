/* Dispatchd – Oberfläche. Daten gehen nur über createElement und textContent in die Seite. */
'use strict';
(function () {
  const REFRESH_MS = 60000;
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const DONE_SHOWN = 10;
  const OPEN_SHOWN = 40;

  /* Sprache: Deutsch steht im Code, Englisch kommt aus window.DISPATCHD_EN (static/en.js, nur bei lang="en" geladen).
     tr('Text {name}', { name }) ersetzt Platzhalter wörtlich; fehlt ein Eintrag, gilt der deutsche Text. */
  const EN = document.documentElement.lang === 'en';
  const CAT = (EN && window.DISPATCHD_EN) || null;
  const own = Object.prototype.hasOwnProperty;
  function tr(text, values) {
    let s = CAT && own.call(CAT, text) ? CAT[text] : text.split('|')[0];  // „Ziel|audit“: gleiches Wort, andere Bedeutung
    if (values) s = s.replace(/\{(\w+)\}/g, (m, k) => (own.call(values, k) ? String(values[k]) : m));
    return s;
  }
  // Einzahl oder Mehrzahl; {n} ist die Zahl, sofern values sie nicht überschreibt.
  function trn(n, one, many, values) { return tr(n === 1 ? one : many, Object.assign({ n }, values)); }

  const S = {
    state: null,
    admin: null,
    sigs: {},
    built: false,
    lastLoad: null,
    loadFailed: false,
    loading: false,
    loadP: null,
    filter: 'all',
    query: '',
    declineOpen: new Set(),
    declineDraft: new Map(),
    busy: new Set(),
    invites: new Map(),
    confirmLock: null,
    timer: null,
    route: { name: 'arbeit' },
    project: null,          // {key, data, error}
    details: new Map(),     // Schlüssel -> {data, at}: volle Aufgabenlisten für die Team-Zählung
    detailsLoading: false,
    boardMode: 'board',
    showAll: { open: false, done: false },
    menuOpen: null,
    compose: { key: null, kind: 'task', to: '', due: '', where: '', text: '' },
    composeEl: null,
    composeFor: null,
    focusAfter: null,
    acting: false,
    openHidden: false,
  };

  const app = document.getElementById('app');
  const nav = document.getElementById('nav') || document.createElement('nav');
  const toastEl = document.getElementById('toast') || (function () {
    const t = document.createElement('div');
    t.id = 'toast';
    t.className = 'toast';
    t.setAttribute('role', 'status');
    t.setAttribute('aria-live', 'polite');
    t.setAttribute('aria-atomic', 'true');
    document.body.append(t);
    return t;
  })();

  /* ---------- Bausteine ---------- */

  function h(tag, props) {
    const el = document.createElement(tag);
    if (props) {
      for (const k of Object.keys(props)) {
        const v = props[k];
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (let i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach((k) => add(el, k)); return; }
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }

  const ICONS = {
    done: [['path', { d: 'M3 8.6l3.1 3.1L13 4.8' }]],
    new: [['circle', { cx: 8, cy: 8, r: 4.75 }]],
    decision: [['path', { d: 'M8 2.6 13.4 8 8 13.4 2.6 8Z' }]],
    project_new: [['rect', { x: 3, y: 3, width: 10, height: 10 }], ['path', { d: 'M8 5.6v4.8M5.6 8h4.8' }]],
    copy: [['rect', { x: 5.5, y: 5.5, width: 8, height: 8 }], ['path', { d: 'M10.5 3.5v-1h-8v8h1' }]],
    refresh: [['path', { d: 'M13.2 8.4A5.2 5.2 0 1 1 11.6 4.3' }], ['path', { d: 'M12.4 1.9v3h-3' }]],
    search: [['circle', { cx: 7, cy: 7, r: 4.5 }], ['path', { d: 'M10.4 10.4 14 14' }]],
    chevron: [['path', { d: 'M6 3.5 10.5 8 6 12.5' }]],
    back: [['path', { d: 'M10 3.5 5.5 8 10 12.5' }]],
    close: [['path', { d: 'M4 4l8 8M12 4l-8 8' }]],
    sun: [['circle', { cx: 8, cy: 8, r: 2.75 }], ['path', { d: 'M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4' }]],
    moon: [['path', { d: 'M13.2 9.6A5.6 5.6 0 0 1 6.4 2.8a5.6 5.6 0 1 0 6.8 6.8Z' }]],
    inbox: [['path', { d: 'M2.5 3.5h11v9h-11z' }], ['path', { d: 'M2.5 9h3l1 1.75h3L10.5 9h3' }]],
    projects: [['path', { d: 'M2.5 3.5h11v9h-11z' }], ['path', { d: 'M2.5 6.5h11M6.5 6.5v6' }]],
    team: [['circle', { cx: 6, cy: 5.75, r: 2.25 }], ['path', { d: 'M2 13.2c0-2.3 1.8-3.7 4-3.7s4 1.4 4 3.7' }], ['path', { d: 'M10.6 3.7a2.1 2.1 0 0 1 0 4.1M11.6 9.7c1.5.4 2.4 1.6 2.4 3.5' }]],
    activity: [['path', { d: 'M1.5 8.5h3l2-5 3 9 2-4h3' }]],
    admin: [['path', { d: 'M2.5 4.5h2.5M8 4.5h5.5M2.5 11.5h6.5M12 11.5h1.5' }], ['circle', { cx: 6.5, cy: 4.5, r: 1.5 }], ['circle', { cx: 10.5, cy: 11.5, r: 1.5 }]],
    play: [['path', { d: 'M5 3.5v9l7-4.5Z' }]],
    pause: [['path', { d: 'M5.5 3.5v9M10.5 3.5v9' }]],
    undo: [['path', { d: 'M5.5 6.5h5a3 3 0 0 1 0 6h-3' }], ['path', { d: 'M7.5 4 5 6.5 7.5 9' }]],
    more: [['path', { d: 'M3.5 8h.01M8 8h.01M12.5 8h.01' }]],
    board: [['path', { d: 'M2.5 2.5h3v11h-3zM6.5 2.5h3v8h-3zM10.5 2.5h3v5h-3z' }]],
    list: [['path', { d: 'M2.5 4h11M2.5 8h11M2.5 12h11' }]],
    send: [['path', { d: 'M2.5 8h10M9 4.5 12.5 8 9 11.5' }]],
  };
  function icon(name, cls) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('class', 'ic' + (cls ? ' ' + cls : '') + (name === 'more' ? ' ic-dots' : ''));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    for (const [tag, attrs] of ICONS[name] || []) {
      const p = document.createElementNS(SVG_NS, tag);
      for (const a of Object.keys(attrs)) p.setAttribute(a, String(attrs[a]));
      svg.append(p);
    }
    return svg;
  }
  function label(text, cls) { return h('span', { class: 'lbl' + (cls ? ' ' + cls : ''), text }); }
  function tag(text, cls, tone) { return h('span', { class: 'tag' + (cls ? ' ' + cls : ''), 'data-tone': tone || null, text }); }
  function btn(text, props) {
    return h('button', Object.assign({ type: 'button', class: 'btn' }, props || {}), text);
  }
  function safeId(s) { return String(s || '').replace(/[^a-zA-Z0-9_-]/g, '_'); }

  /* ---------- Zeit ---------- */

  function tz() { return (S.state && S.state.tz) || 'Europe/Berlin'; }
  const fmtCache = new Map();
  function fmt(key, opts) {
    const k = key + '|' + tz();
    if (!fmtCache.has(k)) fmtCache.set(k, new Intl.DateTimeFormat(key.startsWith('day') ? 'en-CA' : (EN ? 'en-US' : 'de-DE'), Object.assign({ timeZone: tz() }, opts, EN ? { hourCycle: 'h23' } : null)));
    return fmtCache.get(k);
  }
  function parse(iso) { const d = new Date(iso); return isNaN(d) ? null : d; }
  function dayKey(iso) {
    const d = parse(iso);
    return d ? fmt('day', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(d) : '';
  }
  function hm(iso) {
    const d = parse(iso);
    return d ? fmt('hm', { hour: '2-digit', minute: '2-digit' }).format(d) : '';
  }
  function todayKey() { return (S.state && S.state.today) || dayKey(new Date().toISOString()); }
  function shiftDay(key, n) {
    const d = new Date(key + 'T12:00:00Z');
    d.setUTCDate(d.getUTCDate() + n);
    return d.toISOString().slice(0, 10);
  }
  // Letzter Tag dieser Woche (Sonntag).
  function weekEnd(key) {
    const dow = new Date(key + 'T12:00:00Z').getUTCDay();
    return shiftDay(key, (7 - dow) % 7);
  }
  // Datumsformat: Deutsch über Intl; Englisch "Tue, 20 Oct" / "20 October 2026" aus festen Teilen (gleiche Monatskürzel überall).
  function dateFmt(opts, order) {
    const o = Object.assign({ timeZone: 'UTC' }, opts);
    if (!EN) return new Intl.DateTimeFormat('de-DE', o);
    const f = new Intl.DateTimeFormat('en-US', o);
    return { format: (d) => { const p = {}; for (const x of f.formatToParts(d)) p[x.type] = x.value; return order(p); } };
  }
  const longDay = dateFmt({ weekday: 'long', day: 'numeric', month: 'long' }, (p) => p.weekday + ', ' + p.day + ' ' + p.month);
  const shortDay = dateFmt({ weekday: 'short', day: 'numeric', month: 'short' }, (p) => p.weekday + ', ' + p.day + ' ' + p.month);
  // Heute, Gestern, Morgen als Schlüssel (sprachunabhängig), sonst null.
  function relDay(key) {
    if (key === todayKey()) return 'Heute';
    if (key === shiftDay(todayKey(), -1)) return 'Gestern';
    if (key === shiftDay(todayKey(), 1)) return 'Morgen';
    return null;
  }
  function dayName(key, short) {
    if (!key) return '';
    const rel = relDay(key);
    if (rel) return tr(rel);
    const d = parse(key + 'T12:00:00Z'); // ein ungültiges Datum aus einer Roadmap darf die Seite nicht leeren
    return d ? (short ? shortDay : longDay).format(d) : key;
  }
  const weekdayOnly = dateFmt({ weekday: 'long' }, (p) => p.weekday);
  const dateOnly = dateFmt({ day: 'numeric', month: 'long', year: 'numeric' }, (p) => p.day + ' ' + p.month + ' ' + p.year);
  const dateShort = dateFmt({ day: 'numeric', month: 'short', year: 'numeric' }, (p) => p.day + ' ' + p.month + ' ' + p.year);
  function dayTitle(key) {
    const rel = relDay(key);
    return rel ? tr(rel) : weekdayOnly.format(new Date(key + 'T12:00:00Z'));
  }
  function when(iso) {
    if (!iso) return '';
    return dayName(dayKey(iso), true) + ', ' + hm(iso);
  }
  function daysSince(n) {
    if (n == null) return null;
    if (n <= 0) return tr('seit heute offen');
    if (n === 1) return tr('seit gestern offen');
    return tr('seit {n} Tagen offen', { n });
  }
  function dueText(due) {
    if (!due) return null;
    const key = String(due).slice(0, 10);
    const today = todayKey();
    const text = tr('Termin {day}', { day: dayName(key, true) });
    if (key < today) return { text, late: true, tone: 'danger', word: tr('überfällig') };
    if (key <= shiftDay(today, 3)) return { text, late: false, tone: 'warn', word: key === today ? null : tr('bald fällig') };
    return { text, late: false, tone: null, word: null };
  }
  function dueEl(due) {
    if (!due) return null;
    return h('span', { class: 'due', 'data-tone': due.tone || null }, due.text, due.word ? tag(due.word, 'tag-due', due.tone) : null);
  }

  /* ---------- Daten-Helfer ---------- */

  function people() { return (S.state && S.state.people) || []; }
  function me() { return (S.state && S.state.me && S.state.me.kz) || ''; }
  function nameOf(kz) {
    if (!kz) return '';
    const p = people().find((x) => x.kz === kz) || ((S.admin && S.admin.people) || []).find((x) => x.kz === kz);
    return p ? p.name : kz;
  }
  // Herkunft: wer hat es angelegt (neu: by/via, alt: aus der git-Historie „made“) und wer hat es zugeteilt („took“).
  function firstName(kz) { return (nameOf(kz) || kz || '').split(' ')[0]; }
  function whoWord(kz, via, name) {
    if (!kz) return name || tr('jemandem');
    const mine = kz === me(), fn = firstName(kz);
    if (via === 'claude') return mine ? tr('deinem Claude') : tr(/[sxzß]$/.test(fn) ? '{name}’ Claude' : '{name}s Claude', { name: fn });
    return mine ? tr('dir') : fn;
  }
  function source(x) {
    if (x.from) return { kz: x.from, via: x.via };       // Vorschlag
    if (x.by) return { kz: x.by, via: x.via, at: x.made && x.made.at };
    return x.made || null;                                // alte Zeile: aus git
  }
  // Prio: jemand anderes hat sie dir zugeteilt (per Hand oder per Claude), oder ein Mensch hat sie per Hand eingetragen.
  function isPrio(x) {
    if (!x) return false;
    if (x.from) return true;
    if (!x.assignee) return false;  // ohne Zuständigen ist nichts zugeteilt
    const owner = x.assignee;
    const giver = x.by || (x.took && x.took.kz);
    const via = x.by ? x.via : x.made && x.made.via;  // alte Zeile: Weg aus git
    return via === 'hand' || !!(giver && giver !== owner);
  }
  function unknownOrigin(x) {
    const src = source(x);
    return !src || (!src.kz && !src.name);
  }
  function originText(x) {
    if (unknownOrigin(x)) return tr('Herkunft nicht erfasst');
    const src = source(x);
    const who = whoWord(src.kz, src.via, src.name);
    let s = src.at ? tr('Von {who}, {when}', { who, when: when(src.at) }) : tr('Von {who}', { who });
    const tk = x.took;
    if (tk && tk.kz) {
      const owner = x.assignee || me();
      let what;
      if (tk.kz === owner) {
        const self = tk.kz === me();
        what = tk.how === 'take' ? (self ? tr('dein Claude hat sie für dich übernommen') : tr('{who} hat sie übernommen', { who: whoWord(tk.kz, 'claude') }))
          : tk.how === 'start' ? (self ? tr('du hast sie dir mit Starten genommen') : tr('{name} hat sie mit Starten übernommen', { name: firstName(tk.kz) }))
          : (self ? tr('du hast dich eingetragen') : tr('{name} hat sich eingetragen', { name: firstName(tk.kz) }));
      } else {
        what = tr('zugeteilt von {who}', { who: whoWord(tk.kz, tk.via) });
      }
      s += ' · ' + tr('{what}, {when}', { what, when: when(tk.at) });
    }
    return s;
  }
  function originEl(x) {
    const text = originText(x), prio = isPrio(x);
    return h('span', { class: 'origin' + (prio ? ' is-prio' : '') + (unknownOrigin(x) ? ' is-unknown' : '') },
      prio ? tag(tr('Prio'), 'tag-prio') : null, text);
  }
  // Zustandswort aus dem Server („Lage“): feste Wörter und zwei Muster mit Platzhalter.
  function stateWord(w) {
    const wait = /^wartet auf (.+)$/.exec(w);
    if (wait) return tr('wartet auf {names}', { names: wait[1] });
    const rest = /^ruht seit (\d+) Tagen$/.exec(w);
    if (rest) return tr('ruht seit {n} Tagen', { n: rest[1] });
    return tr(w);
  }
  function projectOf(key) { return ((S.state && S.state.projects) || []).find((x) => x.key === key) || null; }
  function projectTitle(key, fallback) {
    const p = projectOf(key);
    return (p && p.title) || fallback || key || '';
  }
  function can(fn) { return typeof api[fn] === 'function'; }
  function isAdmin() { return !!(S.state && S.state.me && S.state.me.role === 'admin') && can('admin'); }
  const WORDS = ['Kein', 'Ein', 'Zwei', 'Drei', 'Vier', 'Fünf', 'Sechs', 'Sieben', 'Acht', 'Neun', 'Zehn', 'Elf', 'Zwölf'];
  function countWord(n) { return n < WORDS.length ? tr(WORDS[n]) : String(n); }
  function openProposals() {
    const fm = (S.state && S.state.for_me) || {};
    return (fm.proposals || []).filter((p) => p.status === 'open' || !p.status)
      .sort((a, b) => isPrio(b) - isPrio(a) || a.id - b.id);
  }

  /* ---------- Schnittstelle ----------
     Alle Serverzugriffe laufen über dieses eine Objekt. Eine andere Hülle
     (zum Beispiel eine Seite in der Claude-App) setzt vorher window.DISPATCHD_API.
     Dort gibt es nur state() und respond(); alles Schreibende fragt can() ab.
     Fehler kommen als Objekt {status?, message?}. */

  const ARTIFACT = !!window.DISPATCHD_API;
  const api = window.DISPATCHD_API || httpApi();

  function httpApi() {
    const token = { state: '', admin: '' };
    function fail(status, message) { return { status, message }; }
    async function read(r) { try { return await r.json(); } catch (e) { return {}; } }
    async function get(url) {
      let r;
      try { r = await fetch(url, { headers: { accept: 'application/json' }, cache: 'no-store', credentials: 'same-origin' }); } catch (e) { throw fail(0, tr('Keine Verbindung zum Server.')); }
      const data = await read(r);
      if (!r.ok) throw fail(r.status, data.message || null);
      return data;
    }
    async function send(url, body, csrf) {
      let r;
      try {
        r = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json', 'x-csrf': csrf || '' }, body: JSON.stringify(body) });
      } catch (e) { throw fail(0, tr('Keine Verbindung zum Server. Versuch es gleich noch einmal.')); }
      const data = await read(r);
      if (r.status === 401) throw fail(401, tr('Dieses Gerät ist nicht mehr angemeldet.'));
      if (r.status === 403) throw fail(403, data.message || tr('Die Sitzung ist abgelaufen. Lade die Seite neu.'));
      if (!r.ok || data.ok === false) throw fail(r.status, data.message || null);
      return data;
    }
    return {
      state: async () => { const st = await get('/api/state'); token.state = st.csrf || ''; return st; },
      project: (key) => get('/api/project?key=' + encodeURIComponent(key)),
      respond: (id, accept, reason) => {
        const body = { proposal_id: id, accept: !!accept };
        if (!accept && reason) body.reason = reason;
        return send('/api/respond', body, token.state);
      },
      task: (key, ref, action, value) => send('/api/task', { key, ref, action, value: value || '' }, token.state),
      compose: (body) => send('/api/compose', body, token.state),
      draft: (id, action, text) => send('/api/draft', { id: String(id), action, text: text || '' }, token.state),
      share: (key, on) => send('/api/project/share', { key, on: !!on }, token.state),
      hide: (key, on) => send('/api/project/hide', { key, on: !!on }, token.state),
      admin: async () => { const a = await get('/api/admin'); token.admin = a.csrf || ''; return a; },
      adminPerson: (kz, name) => send('/api/admin/person', { kz, name }, token.admin || token.state),
      adminInvite: (kz) => send('/api/admin/invite', { kz }, token.admin || token.state),
      adminActive: (kz, active) => send('/api/admin/active', { kz, active: !!active }, token.admin || token.state),
    };
  }

  // Ruft eine api-Funktion auf und liefert immer {ok, data}.
  async function call(fn) {
    try {
      const d = await fn();
      return { ok: !(d && d.ok === false), data: d || {} };
    } catch (e) {
      return { ok: false, data: { message: (e && e.message) || null, status: e && e.status } };
    }
  }

  /* Eine schreibende Aktion: Knöpfe im Bereich sperren, Meldung zeigen, Daten neu laden.
     Nach jeder Aktion wird neu geladen, weil sich der Verweis einer Aufgabe ändern kann. */
  async function act(scope, fn, okText) {
    if (S.acting) return { ok: false, data: {} };
    S.acting = true;
    const ctrls = scope ? [...scope.querySelectorAll('button, input, select, textarea, summary')] : [];
    const was = ctrls.map((c) => c.disabled);
    ctrls.forEach((c) => { c.disabled = true; });
    if (scope) scope.setAttribute('aria-busy', 'true');
    const focusAfter = S.focusAfter;
    S.focusAfter = null;
    const res = await call(fn);
    if (!res.ok && res.data.status === 401) { S.acting = false; showGate(); return res; }
    if (res.ok) toast(res.data.message || okText || tr('Gespeichert.'));
    else toast(res.data.message || tr('Das hat nicht geklappt. Versuch es noch einmal.'), 'error');
    await load(false, true);
    S.acting = false;
    ctrls.forEach((c, i) => { c.disabled = was[i]; });
    if (scope) scope.removeAttribute('aria-busy');
    S.focusAfter = focusAfter;
    renderView(true);
    return res;
  }

  /* ---------- Auftrag für die Claude-Sitzung ---------- */

  function showPrompt(text, title) {
    const old = document.getElementById('prompt-dlg');
    if (old) old.remove();
    const area = h('textarea', { class: 'input prompt-text', id: 'prompt-text', readonly: 'readonly', rows: '14', spellcheck: 'false' });
    area.value = text;
    const copy = btn([icon('done'), tr('Kopieren')], { class: 'btn btn-ink' });
    const close = btn(tr('Schließen'), { class: 'btn btn-quiet', onclick: () => dlg.close() });
    const dlg = h('dialog', { class: 'prompt-dlg', id: 'prompt-dlg', 'aria-labelledby': 'prompt-t' },
      h('h2', { class: 'prompt-title', id: 'prompt-t', text: tr('Auftrag für deine Claude-Sitzung') }),
      h('p', { class: 'prompt-hint', text: tr('Kopier den Text und füg ihn in die Claude-Sitzung des Projekts ein. Dann weiß Claude, woran ihr arbeitet, und hakt die Aufgabe nach dem Bericht ab.') }),
      h('label', { class: 'sr-only', for: 'prompt-text', text: tr('Auftrag zu: {title}', { title: title || '' }) }),
      area, h('div', { class: 'prompt-actions' }, close, copy));
    copy.addEventListener('click', () => {
      const ok = () => { toast(tr('Auftrag kopiert. Füg ihn in die Claude-Sitzung ein.')); dlg.close(); };
      const fallback = () => {
        area.focus(); area.select();
        try { if (document.execCommand('copy')) { ok(); return; } } catch (e) { /* weiter unten */ }
        toast(tr('Kopieren ging nicht automatisch. Der Text ist markiert: drück jetzt ⌘C.'), 'error');
      };
      try { navigator.clipboard.writeText(text).then(ok, fallback); } catch (e) { fallback(); }
    });
    dlg.addEventListener('close', () => dlg.remove());
    document.body.append(dlg);
    dlg.showModal();
    copy.focus();
  }

  /* ---------- Meldungen ---------- */

  let toastTimer = null;
  function toast(text, kind) {
    clearTimeout(toastTimer);
    toastEl.textContent = '';
    toastEl.className = 'toast is-on' + (kind === 'error' ? ' is-error' : '');
    toastEl.append(h('span', { class: 'toast-text', text }));
    toastEl.append(btn('', { class: 'btn btn-icon toast-close', 'aria-label': tr('Meldung schließen'), onclick: hideToast }));
    toastEl.lastChild.append(icon('close'));
    toastTimer = setTimeout(hideToast, kind === 'error' ? 10000 : 7000);
  }
  function hideToast() {
    toastEl.className = 'toast';
    toastEl.textContent = '';
  }

  async function copy(text, button) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (e) {
      const ta = h('textarea', { class: 'offscreen', readonly: true, 'aria-hidden': 'true' });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch (e2) { ok = false; }
      ta.remove();
    }
    if (button) {
      const lab = button.querySelector('.btn-text');
      const prev = lab ? lab.textContent : '';
      if (lab) lab.textContent = ok ? tr('Kopiert') : tr('Nicht kopiert');
      button.classList.toggle('is-done', ok);
      setTimeout(() => { if (lab) lab.textContent = prev; button.classList.remove('is-done'); }, 2000);
    }
    if (!ok) toast(tr('Kopieren hat nicht geklappt. Markiere den Text und kopiere ihn von Hand.'), 'error');
  }
  function copyBtn(getText, what) {
    const b = h('button', { type: 'button', class: 'btn btn-quiet btn-copy', 'aria-label': tr('{what} kopieren', { what }) },
      icon('copy'), h('span', { class: 'btn-text', text: tr('Kopieren') }));
    b.addEventListener('click', () => copy(getText(), b));
    return b;
  }

  function focusLater(sel) {
    requestAnimationFrame(() => {
      const el = typeof sel === 'string' ? document.querySelector(sel) : sel;
      if (!el) return;
      if (!el.hasAttribute('tabindex') && !/^(INPUT|TEXTAREA|BUTTON|A|SELECT|SUMMARY)$/.test(el.tagName)) el.setAttribute('tabindex', '-1');
      el.focus();
    });
  }

  /* ---------- Wege (Routing) ----------
     Website: Adresse mit #. In der Claude-App nur im Speicher. */

  const ROUTES = [
    { id: 'arbeit', title: tr('Meine Arbeit'), icon: 'inbox' },
    { id: 'projekte', title: tr('Projekte'), icon: 'projects' },
    { id: 'team', title: tr('Team'), icon: 'team' },
    { id: 'aktivitaet', title: tr('Aktivität'), icon: 'activity' },
    { id: 'verwaltung', title: tr('Verwaltung'), icon: 'admin', admin: true },
  ];
  const OLD = { 'fuer-mich': 'arbeit', haengt: 'arbeit', zeitstrahl: 'aktivitaet' };

  function parseHash(hash) {
    let s = String(hash || '').replace(/^#/, '');
    try { s = decodeURIComponent(s); } catch (e) { /* bleibt roh */ }
    if (!s) return { name: 'arbeit' };
    if (s.startsWith('p/') && s.length > 2) return { name: 'projekt', key: s.slice(2) };
    if (OLD[s]) return { name: OLD[s] };
    if (ROUTES.some((r) => r.id === s)) return { name: s };
    return null;
  }
  function hashOf(r) { return r.name === 'projekt' ? '#p/' + encodeURI(r.key) : '#' + r.name; }
  function routeLink(r, props, ...kids) {
    return h('a', Object.assign({ href: hashOf(r), 'data-route': '' }, props || {}), kids);
  }
  function projectLink(key, text, cls) {
    return routeLink({ name: 'projekt', key }, { class: cls || 'plink', text: text || projectTitle(key) });
  }

  function go(r) {
    if (!ARTIFACT) {
      const want = hashOf(r);
      try {
        if (location.hash !== want) { location.hash = want; return; }  // hashchange übernimmt
      } catch (e) { /* ohne Adresse: im Speicher weiter */ }
    }
    setRoute(r, true);
  }

  function setRoute(r, focus) {
    if (r.name === 'verwaltung' && S.state && !isAdmin()) r = { name: 'arbeit' };
    const prevKey = S.project && S.project.key;
    S.route = r;
    S.sigs = {};
    S.menuOpen = null;
    if (r.name === 'projekt') {
      if (prevKey !== r.key) {
        S.project = { key: r.key, data: null, error: null };
        S.showAll = { open: false, done: false };
        if (can('project')) loadProject();
      }
    }
    if (!S.built) return;
    renderNav();
    renderView(true);
    if (focus) {
      window.scrollTo(0, 0);
      focusLater('#view-t');
    }
  }

  window.addEventListener('hashchange', () => {
    if (ARTIFACT) return;
    const r = parseHash(location.hash);
    if (r) setRoute(r, true);
  });

  document.addEventListener('click', (e) => {
    const a = e.target && e.target.closest ? e.target.closest('a[data-route]') : null;
    if (!a || e.defaultPrevented || e.button !== 0) return;
    if (!ARTIFACT && (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) return;  // neuer Tab bleibt möglich
    const r = parseHash(a.getAttribute('href'));
    if (!r) return;
    e.preventDefault();
    go(r);
  });
  const skip = document.querySelector('.skip');
  if (skip) skip.addEventListener('click', (e) => { e.preventDefault(); focusLater(document.getElementById('view-t') || app); });

  /* ---------- Gerüst ---------- */

  function buildShell() {
    app.textContent = '';
    app.removeAttribute('aria-busy');
    // Seite in der Claude-App: großer Knopf zur Website, dort liegt der volle Umfang.
    const web = webUrl();
    if (web) {
      app.append(h('a', { class: 'web-cta', href: web + '/', target: '_blank', rel: 'noopener' },
        h('span', { class: 'web-cta-text' }, h('span', { class: 'web-cta-title', text: tr('Zur Website') }), h('span', { class: 'web-cta-host', text: web.replace(/^https:\/\//, '') })),
        h('span', { class: 'web-cta-arrow', 'aria-hidden': 'true', text: '↗' })));
    }
    S.statusEl = h('div', { class: 'status', id: 'status' });
    S.view = h('div', { class: 'view', id: 'view' });
    app.append(S.statusEl, S.view);
    S.built = true;
  }
  function webUrl() {
    return !can('admin') && /^https:\/\//.test((S.state && S.state.web) || '') ? S.state.web : '';
  }

  function renderNav() {
    const props = openProposals().length;
    const tasks = ((S.state && S.state.for_me && S.state.for_me.tasks) || []).length;
    const sig = JSON.stringify([S.route.name, props, tasks, isAdmin()]);
    if (S.sigs.nav === sig) return;
    S.sigs.nav = sig;
    nav.textContent = '';
    const list = h('ul', { class: 'nav-list' });
    const cur = S.route.name === 'projekt' ? 'projekte' : S.route.name;
    for (const r of ROUTES) {
      if (r.admin && !isAdmin()) continue;
      let badge = null;
      if (r.id === 'arbeit' && props) badge = h('span', { class: 'nav-n', 'data-tone': 'warn', 'aria-label': trn(props, '{n} Vorschlag wartet', '{n} Vorschläge warten') }, String(props));
      else if (r.id === 'arbeit' && tasks) badge = h('span', { class: 'nav-n', 'aria-label': trn(tasks, '{n} offene Aufgabe', '{n} offene Aufgaben') }, String(tasks));
      list.append(h('li', null, routeLink({ name: r.id }, { class: 'nav-link', 'aria-current': cur === r.id ? 'page' : null },
        icon(r.icon, 'nav-ic'), h('span', { class: 'nav-text', text: r.title }), badge)));
    }
    nav.append(list);
    const a = nav.querySelector('[aria-current="page"]');
    if (a && nav.scrollWidth > nav.clientWidth) {
      const l = a.offsetLeft - nav.offsetLeft;
      if (l < nav.scrollLeft || l + a.offsetWidth > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = Math.max(0, l - 16);
    }
  }

  function viewHead(title, sub, opts) {
    const o = opts || {};
    const head = h('header', { class: 'sec-head' + (o.cls ? ' ' + o.cls : '') },
      o.before || null,
      h('h1', { class: 'sec-title is-big', id: 'view-t', tabindex: '-1', text: title }),
      sub ? h('p', { class: 'sec-sub', text: sub }) : null,
      o.after || null);
    return head;
  }
  function block(title, kids, opts) {
    const o = opts || {};
    const id = o.id || null;
    return h('section', { class: 'block' + (o.cls ? ' ' + o.cls : ''), 'aria-labelledby': id ? id + '-t' : null, id },
      h('h2', { class: 'block-title' + (o.small ? ' is-small' : ''), id: id ? id + '-t' : null },
        h('span', { text: title }), o.count != null ? h('span', { class: 'lbl', text: String(o.count) }) : null),
      kids);
  }

  // Wird gerade getippt? Dann baut eine automatische Aktualisierung die Ansicht nicht um.
  function editing() {
    const a = document.activeElement;
    if (!a || !S.view || !S.view.contains(a)) return false;
    return /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) && a.type !== 'search';
  }

  function renderView(force) {
    if (!S.built || !S.state) return;
    if (!force && editing()) return;
    const id = document.activeElement && S.view.contains(document.activeElement) ? document.activeElement.id : '';
    const n = S.route.name;
    if (n === 'arbeit') renderArbeit(force);
    else if (n === 'projekte') renderProjekte(force);
    else if (n === 'projekt') renderProjekt(force);
    else if (n === 'team') renderTeam(force);
    else if (n === 'aktivitaet') renderAktivitaet(force);
    else if (n === 'verwaltung') renderVerwaltung(force);
    if (S.focusAfter) { const f = S.focusAfter; S.focusAfter = null; f(); }
    else if (id) {
      const el = document.getElementById(id);
      if (el && el !== document.activeElement) el.focus({ preventScroll: true });
    }
  }

  /* ---------- Statuszeile ---------- */

  function renderStatus() {
    const st = S.state;
    const el = S.statusEl;
    if (!el) return;
    el.textContent = '';
    const notes = h('div', { class: 'status-notes' });
    if (S.loadFailed) {
      notes.append(h('p', { class: 'note is-error', 'data-tone': 'danger' }, h('span', { class: 'dot dot-red', 'aria-hidden': 'true' }),
        tr('Aktualisieren hat nicht geklappt. Du siehst den Stand von {time} Uhr.', { time: S.lastLoad ? hm(S.lastLoad.toISOString()) : tr('vorhin') })));
    }
    if (st.stale) {
      notes.append(h('p', { class: 'note', 'data-tone': 'warn' }, h('span', { class: 'dot dot-yellow', 'aria-hidden': 'true' }),
        tr('Die Projektliste ist nicht aktuell. Neue Einträge erscheinen etwas später.')));
    }
    if (st.pending > 0) {
      notes.append(h('p', { class: 'note', 'data-tone': 'warn' }, h('span', { class: 'dot dot-yellow', 'aria-hidden': 'true' }),
        trn(st.pending, 'Ein Eintrag wartet noch darauf, in die Roadmap übernommen zu werden.', '{n} Einträge warten noch darauf, in die Roadmap übernommen zu werden.')));
    }
    const right = h('div', { class: 'status-right' },
      h('span', { class: 'lbl', text: S.lastLoad ? tr('Stand {time}', { time: hm(S.lastLoad.toISOString()) }) : '' }));
    const rb = h('button', { type: 'button', class: 'btn btn-quiet btn-refresh', onclick: () => load(true, true) }, icon('refresh'), h('span', { class: 'btn-text', text: S.loading ? tr('Lädt …') : tr('Aktualisieren') }));
    if (S.loading) { rb.disabled = true; rb.classList.add('is-loading'); }
    right.append(rb);
    el.append(notes, right);
  }

  /* ---------- Meine Arbeit ---------- */

  const DUE_GROUPS = [
    ['late', tr('Überfällig'), 'danger'],
    ['today', tr('Heute'), 'warn'],
    ['week', tr('Diese Woche'), null],
    ['later', tr('Später'), null],
    ['none', tr('Ohne Termin'), null],
  ];
  function dueGroup(due) {
    if (!due) return 'none';
    const k = String(due).slice(0, 10);
    const t = todayKey();
    if (k < t) return 'late';
    if (k === t) return 'today';
    if (k <= weekEnd(t)) return 'week';
    return 'later';
  }

  // Konzept-Entwurf zur Durchsicht. Freigeben und Verwerfen brauchen einen zweiten Klick (kein confirm() im Rahmen).
  function draftCard(x) {
    const mine = x.owner === me();
    const card = h('article', { class: 'card draft-card', 'aria-labelledby': 'dr-' + x.id });
    const go = (action, text) => act(card, () => api.draft ? api.draft(x.id, action, text) : Promise.reject(new Error(tr('nicht verfügbar'))));
    const two = (label, action, cls) => {
      const b = btn(label, { class: 'btn btn-sm' + (cls ? ' ' + cls : '') });
      b.onclick = () => { if (b.dataset.armed) { go(action); return; } b.dataset.armed = '1'; b.textContent = tr('{label}: wirklich?', { label }); };
      return b;
    };
    const ol = h('ol', { class: 'draft-phases' });
    for (const ph of x.phases || []) {
      const ul = h('ul', { class: 'draft-steps' });
      for (const stp of ph.steps || []) ul.append(h('li', null, stp.text,
        stp.done_when ? h('span', { class: 'dim', text: ' · ' + tr('fertig, wenn: {text}', { text: stp.done_when }) }) : null,
        stp.who ? tag(firstName(stp.who), 'tag-dim') : null));
      ol.append(h('li', null, h('p', { class: 'draft-phase', text: ph.name }), ul));
    }
    const revs = h('ul', { class: 'draft-revs' });
    for (const r of x.reviews || []) revs.append(h('li', { class: r.current ? '' : 'dim' },
      h('span', { class: 'kz', text: r.kz }), ' ', r.kind === 'ok' ? tr('✓ passt') : tr('Kommentar: {text}', { text: r.text }), r.current ? null : ' ' + tr('(frühere Version)')));
    const note = !api.draft ? null : h('textarea', { class: 'input', rows: 2, placeholder: tr('Was soll anders werden?'), 'aria-label': tr('Kommentar zum Konzept') });
    const okDone = (x.ok || []).includes(me());
    card.append(...[
      h('div', { class: 'card-head' }, h('span', { class: 'lbl', text: tr('Konzept D{id} · Version {version}', { id: x.id, version: x.version }) }),
        tag(mine ? tr('du gibst frei') : tr('gibt frei: {name}', { name: firstName(x.owner) }), mine ? 'tag-prio' : 'tag-dim')),
      h('h3', { class: 'draft-title', id: 'dr-' + x.id, text: x.title }),
      h('p', { class: 'lbl mono', text: x.key }),
      h('dl', { class: 'proj-facts' },
        h('div', { class: 'pf pf-wide' }, h('dt', { text: tr('Ziel') }), h('dd', { text: x.goal })),
        x.scope ? h('div', { class: 'pf pf-wide' }, h('dt', { text: tr('Abgrenzung') }), h('dd', { text: x.scope })) : null),
      ol,
      revs.childNodes.length ? revs : null,
      x.missing && x.missing.length ? h('p', { class: 'lbl', text: tr('Noch keine Antwort von: {names}', { names: x.missing.map(firstName).join(', ') }) }) : null,
      note,
      !api.draft ? h('p', { class: 'lbl', text: tr('Antworten geht auf der Website oder in Claude.') }) : h('div', { class: 'row-actions' },
        okDone ? null : btn(tr('✓ Passt'), { class: 'btn btn-sm', onclick: () => go('ok') }),
        btn(tr('Kommentar senden'), { class: 'btn btn-sm', onclick: () => { if (note.value.trim()) go('comment', note.value.trim()); else note.focus(); } }),
        mine ? two(tr('Freigeben'), 'release', 'btn-done') : null,
        (mine || x.author === me()) ? two(tr('Verwerfen'), 'discard') : null)].filter(Boolean));  // append schreibt null sonst als Text
    return card;
  }

  function renderArbeit(force) {
    const st = S.state;
    const fm = st.for_me || { proposals: [], tasks: [], sent: [] };
    const props = openProposals();
    const tasks = fm.tasks || [];
    const sent = fm.sent || [];
    const stuck = (st.stuck || []).filter((t) => t.age == null || t.age > 14).sort((a, b) => (b.age || 0) - (a.age || 0));
    const sig = JSON.stringify(['arbeit', fm, stuck, [...S.declineOpen], todayKey()]);
    if (!force && S.sigs.view === sig) return;
    S.sigs.view = sig;

    const parts = [];
    if ((fm.drafts || []).length) parts.push(trn(fm.drafts.length, 'Ein Konzept wartet auf Durchsicht.', '{n} Konzepte warten auf Durchsicht.'));
    if (props.length) parts.push(trn(props.length, 'Ein Vorschlag wartet auf deine Antwort.', '{n} Vorschläge warten auf deine Antwort.', { n: countWord(props.length) }));
    if (tasks.length) parts.push(trn(tasks.length, 'Du hast eine offene Aufgabe.', 'Du hast {n} offene Aufgaben.'));
    const late = tasks.filter((x) => dueGroup(x.due) === 'late').length;
    if (late) parts.push(trn(late, 'Eine ist überfällig.', '{n} sind überfällig.'));

    const v = S.view;
    v.textContent = '';
    v.append(viewHead(tr('Meine Arbeit'), parts.length ? parts.join(' ') : tr('Nichts wartet auf dich.'), { cls: 'head-work' }));

    const main = h('div', { class: 'work-main' });
    const side = h('aside', { class: 'work-side', 'aria-label': tr('Hängt und gesendete Vorschläge') });

    // Konzepte zur Durchsicht
    const drafts = fm.drafts || [];
    if (drafts.length) {
      const g = h('div', { class: 'drafts' });
      for (const x of drafts) g.append(draftCard(x));
      main.append(block(tr('Konzepte zur Durchsicht'), [h('p', { class: 'block-hint', text: tr('Neue Teamprojekte. Sie stehen erst nach der Freigabe in der Roadmap.') }), g], { id: 'b-drafts', count: drafts.length }));
    }

    // Vorschläge an mich
    if (props.length) {
      const grid = h('div', { class: 'slips' });
      for (const p of props) grid.append(slip(p));
      main.append(block(tr('Vorschläge an dich'), grid, { id: 'b-props', count: props.length }));
    }

    // Meine Aufgaben nach Termin
    const tb = h('div', { class: 'due-groups' });
    if (!tasks.length) tb.append(h('p', { class: 'empty', text: tr('Keine offenen Aufgaben. Neue Aufgaben legst du auf einer Projektseite an.') }));
    // Prio: von einem Menschen per Hand vergeben. Steht immer ganz oben, vor allen Terminen.
    for (const [gid, gname, gtone] of [['prio', tr('Prio'), null], ...DUE_GROUPS]) {
      const items = tasks.filter((x) => gid === 'prio' ? isPrio(x) : !isPrio(x) && dueGroup(x.due) === gid)
        .sort((a, b) => (b.doing ? 1 : 0) - (a.doing ? 1 : 0) || String(a.due || '').localeCompare(String(b.due || '')) || (b.age || 0) - (a.age || 0));
      if (!items.length) continue;
      const ul = h('ul', { class: 'group' });
      for (const t of items) ul.append(myTaskRow(t));
      tb.append(h('section', { class: 'due-group', 'aria-labelledby': 'g-' + gid },
        h('h3', { class: 'group-title', id: 'g-' + gid, 'data-tone': gtone },
          h('span', { text: gname }), h('span', { class: 'lbl', text: String(items.length) })), ul));
    }
    main.append(block(tr('Meine Aufgaben'), tb, { id: 'b-tasks', count: tasks.length || null }));

    // Hängt
    if (stuck.length) {
      const ul = h('ul', { class: 'group stuck' });
      for (const x of stuck) {
        const due = dueText(x.due);
        ul.append(h('li', { class: 'row row-stuck', 'data-tone': x.age >= 30 ? 'danger' : 'warn' },
          h('div', { class: 'age', 'aria-label': tr('{n} Tage offen', { n: x.age }) }, h('span', { class: 'age-n', text: x.age != null ? String(x.age) : '–' }), h('span', { class: 'lbl', text: tr('Tage') })),
          h('div', { class: 'row-main' },
            h('p', { class: 'row-title', text: x.text }),
            h('p', { class: 'row-meta' },
              h('span', { class: 'meta-person', text: nameOf(x.assignee) || tr('niemand zuständig') }),
              originEl(x),
              projectLink(x.project, x.title || projectTitle(x.project), 'plink meta-proj'),
              dueEl(due)))));
      }
      side.append(block(tr('Hängt'), [h('p', { class: 'block-hint', text: trn(stuck.length, 'Eine Aufgabe ist seit mehr als 14 Tagen offen.', '{n} Aufgaben sind seit mehr als 14 Tagen offen.') }), ul], { id: 'b-stuck', count: stuck.length }));
    } else {
      side.append(block(tr('Hängt'), h('p', { class: 'empty', text: tr('Nichts ist länger als 14 Tage offen.') }), { id: 'b-stuck' }));
    }

    // Von mir gesendet
    const sb = [];
    if (!sent.length) sb.push(h('p', { class: 'empty', text: tr('Du hast noch nichts vorgeschlagen.') }));
    else {
      const ul = h('ul', { class: 'group' });
      const order = { open: 0, declined: 1, accepted: 2 };
      const sorted = sent.slice().sort((a, b) => (order[a.status] ?? 3) - (order[b.status] ?? 3) || String(b.created).localeCompare(String(a.created)));
      for (const s of sorted) ul.append(sentRow(s, true));
      sb.push(ul);
    }
    side.append(block(tr('Von mir gesendet'), sb, { id: 'b-sent', count: sent.length || null }));

    v.append(h('div', { class: 'work-grid' }, main, side));
  }

  function sentRow(s, withProject) {
    const tone = s.status === 'accepted' ? 'ok' : s.status === 'declined' ? 'danger' : null;
    const st = s.status === 'accepted' ? tag(tr('angenommen'), 'tag-ok', tone) : s.status === 'declined' ? tag(tr('abgelehnt'), 'tag-no', tone) : tag(tr('offen'), 'tag-open');
    return h('li', { class: 'row row-sent', 'data-tone': tone },
      h('div', { class: 'row-main' },
        h('p', { class: 'row-title', text: s.task }),
        h('p', { class: 'row-meta' },
          h('span', { text: tr('von {from} an {to}', { from: nameOf(s.from), to: nameOf(s.to) }) }),
          withProject && s.project ? projectLink(s.project, projectTitle(s.project), 'plink meta-proj') : null,
          s.created ? h('span', { text: when(s.created) }) : null,
          s.where ? h('span', { class: 'mono', text: s.where }) : null),
        s.status === 'declined' && s.reason ? h('p', { class: 'reason' }, h('span', { class: 'sr-only', text: tr('Grund: ') }), tr('„{text}“', { text: s.reason })) : null),
      h('div', { class: 'row-aside' }, st));
  }

  function myTaskRow(t) {
    const due = dueText(t.due);
    const tid = 'mt-' + safeId(t.project + '-' + t.ref);
    const li = h('li', { class: 'row task-row', 'data-tone': (due && due.late) ? 'danger' : t.doing ? 'info' : null, 'data-ref': t.ref },
      h('div', { class: 'row-main' },
        h('p', { class: 'row-title', id: tid, text: t.text }),
        h('p', { class: 'row-meta' },
          originEl(t),
          projectLink(t.project, t.title || projectTitle(t.project), 'plink meta-proj'),
          t.doing ? tag(tr('in Arbeit'), 'tag-doing', 'info') : null,
          dueEl(due),
          daysSince(t.age) ? h('span', { text: daysSince(t.age) }) : null)));
    if (can('task')) {
      const actions = h('div', { class: 'row-actions' });
      const run = (action) => {
        const rows = [...S.view.querySelectorAll('.task-row')];
        const idx = rows.indexOf(li);
        const text = t.text;
        S.focusAfter = () => {
          const now = [...S.view.querySelectorAll('.task-row')];
          const same = now.find((r) => (r.querySelector('.row-title') || {}).textContent === text);
          const target = same || now[Math.min(idx, now.length - 1)];
          const tb = target && target.querySelector('.row-actions .btn');
          focusLater(tb || '#view-t');
        };
        act(li, () => api.task(t.project, t.ref, action)).then((res) => { if (res.ok && res.data.prompt) showPrompt(res.data.prompt, t.text); });
      };
      actions.append(
        btn([icon(t.doing ? 'pause' : 'play'), t.doing ? tr('Pausieren') : tr('Starten')], { class: 'btn btn-sm', 'aria-describedby': tid, onclick: () => run(t.doing ? 'stop' : 'start') }),
        btn([icon('done'), tr('Erledigt')], { class: 'btn btn-sm btn-done', 'aria-describedby': tid, onclick: () => run('done') }));
      li.append(actions);
    }
    return li;
  }

  function slip(p) {
    const busy = S.busy.has(p.id);
    const declining = S.declineOpen.has(p.id);
    const facts = h('dl', { class: 'facts' });
    const fact = (k, v, extra) => { if (!v) return; facts.append(h('div', { class: 'fact' }, h('dt', { text: k }), h('dd', null, v, extra || null))); };
    fact(tr('Projekt'), p.project ? projectLink(p.project, projectTitle(p.project)) : null, p.project ? h('span', { class: 'key', text: p.project }) : null);
    fact(tr('Fertig, wenn'), p.done_when);
    fact(tr('Ort'), p.where);

    const actions = h('div', { class: 'slip-actions' });
    const card = h('article', { class: 'slip card' + (busy ? ' is-busy' : ''), 'data-tone': 'warn', 'aria-labelledby': 'slip-' + p.id },
      h('div', { class: 'card-head' },
        label(tr('Vorschlag {id}', { id: p.id }), 'lbl-frame'),
        label(p.created ? when(p.created) : '')),
      h('div', { class: 'slip-body' },
        h('p', { class: 'slip-from' }, originEl(p), ' ', h('span', { class: 'kz', text: p.from })),
        h('h4', { class: 'slip-task', id: 'slip-' + p.id, text: p.task }),
        facts.childNodes.length ? facts : null),
      actions);

    if (!declining) {
      const yes = btn(busy ? tr('Wird gesendet …') : tr('Annehmen'), { class: 'btn btn-primary', disabled: busy, 'aria-describedby': 'slip-' + p.id, onclick: () => respond(p, true) });
      const no = btn(tr('Ablehnen'), { class: 'btn', disabled: busy, 'aria-expanded': 'false', 'aria-describedby': 'slip-' + p.id, onclick: () => { S.declineOpen.add(p.id); renderView(true); focusLater('#reason-' + p.id); } });
      actions.append(yes, no);
    } else {
      const ta = h('textarea', { id: 'reason-' + p.id, class: 'input', rows: 2, maxlength: 500, placeholder: tr('Zum Beispiel: Bin diese Woche nicht da') });
      ta.value = S.declineDraft.get(p.id) || '';
      ta.addEventListener('input', () => S.declineDraft.set(p.id, ta.value));
      const form = h('form', { class: 'decline', 'aria-label': tr('Vorschlag ablehnen') },
        h('label', { class: 'field-label', for: 'reason-' + p.id }, tr('Grund') + ' ', h('span', { class: 'opt', text: tr('(freiwillig)') })),
        ta,
        h('div', { class: 'slip-actions-row' },
          btn(busy ? tr('Wird gesendet …') : tr('Ablehnen'), { type: 'submit', class: 'btn btn-ink', disabled: busy }),
          btn(tr('Abbrechen'), { class: 'btn btn-quiet', disabled: busy, onclick: () => { S.declineOpen.delete(p.id); renderView(true); focusLater('#slip-' + p.id); } })));
      form.addEventListener('submit', (e) => { e.preventDefault(); respond(p, false, ta.value.trim()); });
      actions.append(form);
    }
    return card;
  }

  async function respond(p, accept, reason) {
    if (S.busy.has(p.id)) return;
    S.busy.add(p.id);
    renderView(true);
    const res = await call(() => api.respond(p.id, accept, accept ? undefined : (reason || undefined)));
    S.busy.delete(p.id);
    if (!res.ok && res.data.status === 401) { showGate(); return; }
    if (res.ok) {
      S.declineOpen.delete(p.id);
      S.declineDraft.delete(p.id);
      toast(res.data.message || (accept ? tr('Vorschlag angenommen.') : tr('Vorschlag abgelehnt.')));
      await load(false, true);
      S.focusAfter = () => focusLater(document.querySelector('.slip .btn-primary') || '#view-t');
      renderView(true);
    } else {
      renderView(true);
      toast(res.data.message || tr('Die Antwort ist nicht angekommen. Versuch es noch einmal.'), 'error');
    }
  }

  /* ---------- Projekte (Liste) ---------- */

  function renderProjekte(force) {
    if (!S.sigs.projShell) buildProjekteShell();
    renderProjectList(force);
  }

  function buildProjekteShell() {
    S.sigs.projShell = 'x';
    S.sigs.projList = null;
    const v = S.view;
    v.textContent = '';
    if (S.filter !== 'all' && !people().some((p) => p.kz === S.filter)) S.filter = 'all';
    const sub = h('p', { class: 'sec-sub' });
    v.append(viewHead(tr('Projekte'), null, { after: sub }));

    const seg = h('div', { class: 'seg', role: 'group', 'aria-label': tr('Nach Person filtern') });
    const mk = (val, main, extra) => {
      const b = h('button', { type: 'button', class: 'seg-btn', 'aria-pressed': String(S.filter === val), 'data-val': val },
        h('span', { class: 'seg-main', text: main }), extra ? h('span', { class: 'seg-extra', text: extra }) : null);
      b.addEventListener('click', () => {
        S.filter = val;
        for (const x of seg.querySelectorAll('.seg-btn')) x.setAttribute('aria-pressed', String(x.getAttribute('data-val') === val));
        renderProjectList(true);
      });
      return b;
    };
    seg.append(mk('all', tr('Alle')));
    for (const p of people()) seg.append(mk(p.kz, p.kz, p.name));

    const input = h('input', { type: 'search', id: 'proj-search', class: 'input search-input', placeholder: tr('Projekt, Ziel oder Aufgabe'), autocomplete: 'off', spellcheck: 'false' });
    input.value = S.query;
    input.addEventListener('input', () => { S.query = input.value; renderProjectList(true); });
    const search = h('div', { class: 'search' },
      h('label', { class: 'sr-only', for: 'proj-search', text: tr('Projekte durchsuchen') }), icon('search', 'search-ic'), input);

    const count = h('p', { class: 'proj-count lbl', id: 'proj-count', 'aria-live': 'polite' });
    const list = h('div', { class: 'pgroups', id: 'plist' });
    v.append(h('div', { class: 'tools' }, h('div', { class: 'seg-wrap' }, seg), search), count, list);
    S.plist = { list, count, sub };
  }

  function matches(p) {
    if (S.filter !== 'all') {
      const f = S.filter;
      if (!(p.members || []).includes(f) && !(p.open || []).some((o) => o.assignee === f)) return false;
    }
    const q = S.query.trim().toLowerCase();
    if (!q) return true;
    const hay = [p.title, p.key, p.goal, p.stand, p.status, p.decision && p.decision.text]
      .concat((p.open || []).map((o) => o.text)).filter(Boolean).join(' ').toLowerCase();
    return q.split(/\s+/).every((w) => hay.includes(w));
  }

  function renderProjectList(force) {
    const all = (S.state.projects || []);
    const sig = JSON.stringify([all, S.filter, S.query, todayKey()]);
    if (!force && S.sigs.projList === sig) return;
    S.sigs.projList = sig;
    const { list, count, sub } = S.plist;
    const shown = all.filter(matches).sort((a, b) => String(b.changed || '').localeCompare(String(a.changed || '')));
    const mine = me();
    const teamN = all.filter((p) => p.kind !== 'solo').length;
    const mineN = all.filter((p) => p.kind === 'solo' && p.owner === mine).length;
    const openN = all.filter((p) => p.kind === 'solo' && p.owner === mine && p.shared).length;
    sub.textContent = tr('{team}, {mine}, davon {open} für das Team freigegeben.', {
      team: trn(teamN, '{n} Teamprojekt', '{n} Teamprojekte'), mine: trn(mineN, '{n} eigenes Projekt', '{n} eigene Projekte'), open: openN });
    count.textContent = shown.length === all.length ? tr('Alle {n} Projekte', { n: all.length }) : tr('{shown} von {total} Projekten', { shown: shown.length, total: all.length });
    list.textContent = '';
    if (!shown.length) {
      list.append(h('p', { class: 'empty', text: S.query ? tr('Kein Projekt passt zur Suche.') : tr('Diese Person hat keine Projekte.') }));
      return;
    }
    if (can('share')) {
      list.append(h('div', { class: 'phelp', role: 'note' },
        h('p', { class: 'phelp-title', text: tr('So bearbeitest du die Liste') }),
        h('ul', { class: 'phelp-list' },
          h('li', null, h('strong', { text: tr('Klick auf ein Projekt') }), ' ' + tr('öffnet die Projektseite. Dort legst du Aufgaben an und änderst sie.')),
          h('li', null, h('strong', { text: tr('Teamprojekte') }), ' ' + tr('sieht das ganze Team. Mit „Ausblenden“ verschwindet eins nur bei dir.')),
          h('li', null, h('strong', { text: tr('Meine eigenen') }), ' ' + tr('sieht nur du. Der Knopf „Nur für mich“ gibt eins für das Team frei, „Team sieht es“ nimmt es zurück.')))));
    }
    const groups = [
      ['team', tr('Teamprojekte'), tr('Zwei oder mehr Beteiligte. Das ganze Team sieht sie.'), shown.filter((p) => !p.hidden && p.kind !== 'solo')],
      ['mine', tr('Meine eigenen'), tr('Nur du bist beteiligt. Der Schalter entscheidet, ob das Team sie sieht.'), shown.filter((p) => !p.hidden && p.kind === 'solo' && p.owner === mine)],
      ['shared', tr('Von Kollegen freigegeben'), tr('Eigene Projekte anderer, die sie für das Team freigegeben haben.'), shown.filter((p) => !p.hidden && p.kind === 'solo' && p.owner !== mine)],
    ];
    for (const [id, title, hint, items] of groups) {
      if (!items.length) continue;
      const ul = h('ul', { class: 'plist' });
      for (const p of items) ul.append(projectRow(p));
      list.append(h('section', { class: 'pgroup pgroup-' + id, 'aria-labelledby': 'pg-' + id },
        h('h2', { class: 'block-title', id: 'pg-' + id }, h('span', { text: title }), h('span', { class: 'lbl', text: String(items.length) })),
        h('p', { class: 'pgroup-hint', text: hint }), ul));
    }
    const gone = shown.filter((p) => p.hidden);
    if (gone.length) {
      const ul = h('ul', { class: 'plist' });
      for (const p of gone) ul.append(projectRow(p));
      const d = h('details', { class: 'pgroup pgroup-hidden' },
        h('summary', { class: 'block-title is-small' }, h('span', { text: tr('Ausgeblendet') }), h('span', { class: 'lbl', text: String(gone.length) })),
        h('p', { class: 'pgroup-hint', text: tr('Nur du siehst diese Projekte nicht mehr. Für alle anderen ändert sich nichts.') }), ul);
      if (S.openHidden) d.open = true;
      d.addEventListener('toggle', () => { S.openHidden = d.open; });
      list.append(d);
    }
  }

  function progress(done, total, cls) {
    const pct = total ? Math.round((done / total) * 100) : 0;
    return h('span', { class: 'prog' + (cls ? ' ' + cls : '') },
      h('progress', { class: 'prog-bar', max: String(total || 1), value: String(done), 'aria-hidden': 'true' }),
      h('span', { class: 'prog-text lbl' }, done + ' / ' + total, h('span', { class: 'sr-only', text: ' ' + tr('erledigt, {pct} Prozent', { pct }) })));
  }

  async function setFlag(kind, p, on, scope) {
    const key = p.key;
    S.focusAfter = () => {
      if (S.route.name === 'projekt') { focusLater(document.querySelector('.phead-act button') || '#view-t'); return; }
      const row = document.getElementById('pr-' + safeId(key));
      const li = row && row.closest('.proj');
      const det = li && li.closest('details');
      if (det && !det.open) { focusLater(det.querySelector('summary')); return; }
      focusLater((li && li.querySelector('.proj-act button')) || '#view-t');
    };
    await act(scope, () => api[kind](key, on));
  }

  function flagButtons(p, scope) {
    const out = [];
    if (can('share') && p.kind === 'solo' && p.owner === me() && !p.hidden) {
      out.push(h('button', { type: 'button', class: 'btn proj-switch', 'aria-pressed': String(!!p.shared),
        title: p.shared ? tr('Das Team sieht dieses Projekt. Klick: nur für mich.') : tr('Nur du siehst dieses Projekt. Klick: für das Team freigeben.'),
        onclick: (e) => setFlag('share', p, !p.shared, scope || e.currentTarget.parentNode) },
      h('span', { class: 'proj-switch-dot', 'aria-hidden': 'true' }), p.shared ? tr('Team sieht es') : tr('Nur für mich')));
    }
    if (can('hide') && (p.hidden || p.kind !== 'solo' || p.owner !== me())) {
      out.push(btn(p.hidden ? tr('Einblenden') : tr('Ausblenden'), { class: 'btn btn-quiet',
        title: p.hidden ? tr('Wieder in deiner Liste zeigen') : tr('Nur für dich ausblenden'), onclick: (e) => setFlag('hide', p, !p.hidden, scope || e.currentTarget.parentNode) }));
    }
    return out;
  }

  function projectRow(p) {
    const statusCls = p.status === 'aktiv' ? 'tag-ok' : p.status === 'wartet' ? 'tag-wait' : 'tag-dim';
    const tone = p.status === 'aktiv' ? 'ok' : p.status === 'wartet' ? 'warn' : null;
    const total = (p.open_n || 0) + (p.done_n || 0);
    const head = routeLink({ name: 'projekt', key: p.key }, { class: 'proj-head', id: 'pr-' + safeId(p.key) },
      h('span', { class: 'proj-name' }, h('span', { class: 'proj-title', text: p.title || p.key }), h('span', { class: 'key', text: p.key })),
      h('span', { class: 'proj-meta' },
        p.status ? tag(tr(p.status), statusCls, tone) : null,
        progress(p.done_n || 0, total),
        h('span', { class: 'proj-when lbl', text: p.changed ? when(p.changed) : tr('nie geändert') })),
      icon('chevron', 'chev'));
    const li = h('li', { class: 'proj', 'data-tone': tone }, head);
    const act2 = h('div', { class: 'proj-act' });
    for (const b of flagButtons(p, null)) act2.append(b);
    if (act2.childNodes.length) { li.classList.add('has-act'); li.append(act2); }
    return li;
  }

  /* ---------- Projektseite ---------- */

  async function loadProject() {
    const P = S.project;
    if (!P || !can('project')) return;
    const key = P.key;
    try {
      const d = await api.project(key);
      if (!S.project || S.project.key !== key) return;
      S.project.data = d;
      S.project.error = null;
    } catch (e) {
      if (e && e.status === 401) { showGate(); return; }
      if (!S.project || S.project.key !== key) return;
      S.project.error = { status: e && e.status, message: (e && e.message) || tr('Das Projekt konnte nicht geladen werden.') };
    }
    if (S.route.name === 'projekt' && S.route.key === key) renderView(true);
  }

  // In der Claude-App gibt es keine Projektseite vom Server: Kurzfassung aus der Übersicht.
  function projectFromState(key) {
    const p = projectOf(key);
    if (!p) return null;
    const st = S.state;
    const props = ((st.for_me && st.for_me.proposals) || []).concat((st.for_me && st.for_me.sent) || [])
      .filter((x) => x.project === key && (x.status === 'open' || !x.status));
    return {
      key: p.key, title: p.title, status: p.status, kind: p.kind, owner: p.owner, shared: p.shared, hidden: p.hidden,
      members: p.members || [], can_edit: false, goal: p.goal, stand: p.stand, changed: p.changed,
      tasks: (p.open || []).map((o) => Object.assign({ done: false, by: null, date: null }, o)),
      decisions: p.decision ? [p.decision] : [],
      activity: (st.timeline || []).filter((e) => e.key === key),
      proposals: props, partial: true, open_n: p.open_n || 0, done_n: p.done_n || 0,
    };
  }

  // „Phase 2 von 4 · Name“: die erste Phase mit offenen Aufgaben. Ohne Phasen in der Roadmap nichts.
  function phaseText(phases) {
    if (!phases || !phases.length) return null;
    const i = phases.findIndex((ph) => ph.open > 0);
    if (i < 0) return h('span', { class: 'lbl', text: tr('alle {n} Phasen erledigt', { n: phases.length }) });
    return h('span', { class: 'lbl phase', text: tr('Phase {i} von {n} · {name}', { i: i + 1, n: phases.length, name: phases[i].name }) });
  }

  // Projektkopf: Lage auf einen Blick. Die Werte rechnet der Server (head in project_detail).
  function headBlock(d) {
    const H = d.head;
    if (!H) return null;
    const takeBtn = (t) => (d.can_edit && can('task') && !t.assignee)
      ? btn([icon('play'), tr('Übernehmen')], { class: 'btn btn-sm', onclick: (e) => act(e.currentTarget.closest('li, dd'), () => api.task(d.key, t.ref, 'start'))
        .then((res) => { if (res.ok && res.data.prompt) showPrompt(res.data.prompt, t.text); }) })
      : null;
    const who = (t) => t.assignee ? tag(t.doing ? tr('läuft bei {name}', { name: firstName(t.assignee) }) : tr('bei {name}', { name: firstName(t.assignee) }), t.doing ? 'tag-doing' : 'tag-dim', t.doing ? 'info' : null) : tag(tr('frei'), 'tag-dim');
    const dl = h('dl', { class: 'proj-facts head-facts' });
    const f = (k, val, wide) => dl.append(h('div', { class: 'pf' + (wide ? ' pf-wide' : '') }, h('dt', { text: k }), h('dd', null, val)));
    f(tr('Ziel'), H.goal ? H.goal : h('span', { class: 'dim', text: tr('Noch kein Ziel eingetragen.') }), true);
    f(tr('Zustand'), tag(stateWord(H.state.word), 'tag-state', H.state.tone));
    f(tr('Phase'), H.phase ? tr('Phase {i} von {n} · {name}', { i: H.phase.index, n: H.phase.count, name: H.phase.name }) : h('span', { class: 'dim', text: tr('keine Phasen') }));
    f(tr('Nächster Schritt'), H.next ? h('span', { class: 'head-row' }, h('span', { text: H.next.text }), who(H.next), takeBtn(H.next))
      : h('span', { class: 'dim', text: tr('Nichts offen.') }), true);
    if (H.running.length) {
      const ul = h('ul', { class: 'head-list' });
      for (const t of H.running) ul.append(h('li', null, h('span', { class: 'kz', title: nameOf(t.assignee), text: t.assignee || '?' }), ' ', t.text));
      f(tr('Läuft gerade bei'), ul, true);
    }
    const ul = h('ul', { class: 'head-list' });
    for (const t of H.free) ul.append(h('li', { class: 'head-row' }, h('span', { text: t.text }), takeBtn(t)));
    f(tr('Frei zum Übernehmen'), H.free.length ? [ul, H.free_n > H.free.length ? h('p', { class: 'lbl', text: tr('+ {n} weitere in der Aufgabenliste', { n: H.free_n - H.free.length }) }) : null]
      : h('span', { class: 'dim', text: tr('Alles in dieser Phase hat eine zuständige Person.') }), true);
    return block(tr('Lage'), dl, { id: 'b-head' });
  }

  function renderProjekt(force) {
    const key = S.route.key;
    const P = S.project || { key, data: null, error: null };
    const d = can('project') ? P.data : projectFromState(key);
    const err = can('project') ? P.error : (d ? null : { message: tr('Dieses Projekt gibt es nicht oder es ist nicht für dich freigegeben.') });
    const sig = JSON.stringify(['projekt', key, d, err, S.boardMode, S.showAll, todayKey(), people().map((x) => x.kz)]);
    if (!force && S.sigs.view === sig) return;
    S.sigs.view = sig;
    const v = S.view;
    v.textContent = '';
    const back = routeLink({ name: 'projekte' }, { class: 'back' }, icon('back'), tr('Alle Projekte'));

    if (err) {
      v.append(viewHead(tr('Projekt nicht gefunden'), err.message, { before: back }),
        h('p', { class: 'mono key-line', text: key }));
      return;
    }
    if (!d) {
      v.append(viewHead(projectTitle(key, key), tr('Wird geladen …'), { before: back }),
        h('div', { class: 'skeleton', 'aria-hidden': 'true' }, h('div', { class: 'sk sk-row' }), h('div', { class: 'sk sk-row' }), h('div', { class: 'sk sk-row' })));
      return;
    }

    const tasks = d.tasks || [];
    const doneN = d.partial ? d.done_n : tasks.filter((t) => t.done).length;
    const totalN = d.partial ? d.open_n + d.done_n : tasks.length;
    const statusCls = d.status === 'aktiv' ? 'tag-ok' : d.status === 'wartet' ? 'tag-wait' : 'tag-dim';
    const tone = d.status === 'aktiv' ? 'ok' : d.status === 'wartet' ? 'warn' : null;
    const flags = h('div', { class: 'phead-act' });
    for (const b of flagButtons(d, flags)) flags.append(b);
    const chips = h('ul', { class: 'chips', 'aria-label': tr('Beteiligte') });
    for (const m of d.members || []) {
      const known = people().some((x) => x.kz === m);
      chips.append(h('li', null, h('span', { class: 'kz' + (known ? '' : ' kz-wide'), title: nameOf(m), text: m }),
        known ? h('span', { class: 'sr-only', text: ' ' + nameOf(m) }) : null));
    }
    const meta = h('div', { class: 'phead-meta' },
      h('span', { class: 'key', text: d.key }),
      d.status ? tag(tr(d.status), statusCls, tone) : null,
      d.kind === 'solo' ? tag(d.shared ? tr('eigenes, freigegeben') : tr('eigenes Projekt'), 'tag-dim') : null,
      chips.childNodes.length ? chips : null,
      progress(doneN, totalN, 'prog-wide'),
      phaseText(d.phases),
      d.changed ? h('span', { class: 'lbl', text: tr('geändert {when}', { when: when(d.changed) }) }) : null);
    v.append(viewHead(d.title || d.key, null, { before: back, after: [meta, flags.childNodes.length ? flags : null], cls: 'phead' }));

    if (d.partial) {
      const web = webUrl();
      v.append(h('p', { class: 'note-box', role: 'note' },
        tr('Hier siehst du eine Kurzfassung mit bis zu 8 offenen Aufgaben. Alle Aufgaben und das Eingabefeld gibt es auf der Website.'),
        web ? [' ', h('a', { href: web + '/#p/' + encodeURI(d.key), target: '_blank', rel: 'noopener', text: tr('Projekt auf der Website öffnen') })] : null));
    }

    // Lage, dann Eingabefeld
    const head = headBlock(d);
    if (head) v.append(head);
    if (can('compose') && !d.partial) v.append(composeForm(d));

    // Aufgaben
    v.append(taskSection(d));

    // Offene Vorschläge
    const props = (d.proposals || []).filter((x) => x.status === 'open' || !x.status);
    if (props.length) {
      const mine = props.filter((x) => x.to === me());
      const other = props.filter((x) => x.to !== me());
      const kids = [];
      if (mine.length) { const g = h('div', { class: 'slips' }); for (const x of mine) g.append(slip(x)); kids.push(g); }
      if (other.length) { const ul = h('ul', { class: 'group' }); for (const x of other) ul.append(sentRow(x, false)); kids.push(ul); }
      v.append(block(tr('Offene Vorschläge'), kids, { id: 'b-pprops', count: props.length }));
    }

    // Ziel und Stand
    const dl = h('dl', { class: 'proj-facts' });
    const f = (k, val) => dl.append(h('div', { class: 'pf pf-wide' }, h('dt', { text: k }), h('dd', null, val)));
    if (!d.head) f(tr('Ziel'), d.goal ? d.goal : h('span', { class: 'dim', text: tr('Noch kein Ziel eingetragen.') }));  // sonst steht es in „Lage“
    f(tr('Stand'), d.stand ? d.stand : h('span', { class: 'dim', text: tr('Noch kein Stand eingetragen. Trag oben einen ein.') }));
    v.append(block(d.head ? tr('Stand') : tr('Ziel und Stand'), dl, { id: 'b-goal' }));

    // Entscheidungen
    const decs = d.decisions || [];
    if (decs.length) {
      const ol = h('ol', { class: 'decisions' });
      for (const x of decs) ol.append(h('li', { class: 'decision', 'data-tone': 'info' },
        h('time', { class: 'lbl dec-date', datetime: x.date, text: x.date ? (parse(x.date + 'T12:00:00Z') ? dateShort.format(new Date(x.date + 'T12:00:00Z')) : x.date) : '' }),
        h('p', { class: 'dec-text', text: x.text })));
      v.append(block(tr('Entscheidungen'), ol, { id: 'b-dec', count: decs.length }));
    } else {
      v.append(block(tr('Entscheidungen'), h('p', { class: 'empty', text: tr('Noch keine Entscheidung eingetragen.') }), { id: 'b-dec' }));
    }

    // Verlauf
    const actv = (d.activity || []).slice().sort((a, b) => String(b.time).localeCompare(String(a.time)));
    if (actv.length) {
      const ol = h('ol', { class: 'events events-flat' });
      for (const it of actv.slice(0, 60)) ol.append(eventItem(it, true));
      v.append(block(tr('Verlauf'), ol, { id: 'b-act', count: actv.length }));
    }
  }

  /* Eingabefeld der Projektseite. Das Formular bleibt bei Aktualisierungen erhalten (Entwurf geht nicht verloren). */
  function composeForm(d) {
    const forKey = JSON.stringify([d.key, !!d.can_edit, people().map((p) => p.kz)]);
    if (S.composeEl && S.composeFor === forKey) { syncCompose(); return S.composeEl; }
    if (S.compose.key !== d.key) S.compose = { key: d.key, kind: 'task', to: '', due: '', where: '', text: '' };
    const C = S.compose;
    const canEdit = !!d.can_edit;
    if (!canEdit) { C.kind = 'task'; if (!C.to || C.to === me()) C.to = (people().find((p) => p.kz !== me()) || {}).kz || ''; }
    S.composeFor = forKey;

    const text = h('textarea', { id: 'compose-text', class: 'input compose-text', rows: 2, maxlength: 300, autocomplete: 'off', 'aria-describedby': 'compose-hint' });
    text.value = C.text;
    text.addEventListener('input', () => { C.text = text.value; });
    text.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit ? form.requestSubmit() : submit(); }
    });

    const kinds = h('div', { class: 'seg seg-kind', role: 'radiogroup', 'aria-label': tr('Art des Eintrags') });
    const KINDS_C = [['task', tr('Aufgabe')], ['decision', tr('Entscheidung')], ['stand', tr('Stand')]];
    for (const [val, word] of KINDS_C) {
      const id = 'ck-' + val;
      const r = h('input', { type: 'radio', name: 'compose-kind', id, value: val, class: 'seg-radio' });
      r.checked = C.kind === val;
      r.addEventListener('change', () => { if (r.checked) { C.kind = val; syncCompose(); } });
      kinds.append(h('span', { class: 'seg-item' }, r, h('label', { class: 'seg-btn', for: id, text: word })));
    }

    const to = h('select', { id: 'compose-to', class: 'input' });
    if (canEdit) {
      to.append(h('option', { value: '', text: tr('Niemand') }));
      to.append(h('option', { value: me(), text: tr('Ich ({name})', { name: nameOf(me()) }) }));
    }
    for (const p of people()) if (p.kz !== me()) to.append(h('option', { value: p.kz, text: p.name + ' (' + p.kz + ')' }));
    to.value = C.to;
    to.addEventListener('change', () => { C.to = to.value; syncCompose(); });

    const due = h('input', { type: 'date', id: 'compose-due', class: 'input' });
    due.value = C.due;
    due.addEventListener('input', () => { C.due = due.value; });
    const where = h('input', { type: 'text', id: 'compose-where', class: 'input', maxlength: 300, autocomplete: 'off', spellcheck: 'false', placeholder: tr('Zum Beispiel: Nextcloud/DISPATCHD/Projekte/…') });
    where.value = C.where;
    where.addEventListener('input', () => { C.where = where.value; });

    const fTo = h('div', { class: 'field field-to' }, h('label', { class: 'field-label', for: 'compose-to', text: tr('Für') }), to);
    const fDue = h('div', { class: 'field field-due' }, h('label', { class: 'field-label', for: 'compose-due' }, tr('Termin') + ' ', h('span', { class: 'opt', text: tr('(freiwillig)') })), due);
    const fWhere = h('div', { class: 'field field-grow field-where' }, h('label', { class: 'field-label', for: 'compose-where' }, tr('Ablageort') + ' ', h('span', { class: 'opt', text: tr('(Ordnerpfad, falls es um Dateien geht)') })), where);
    const taskFields = h('div', { class: 'compose-fields' }, fTo, fDue, fWhere);

    const hint = h('p', { class: 'compose-hint', id: 'compose-hint' });
    const send = h('button', { type: 'submit', class: 'btn btn-ink compose-send' }, icon('send'), h('span', { class: 'btn-text' }));
    const form = h('form', { class: 'compose', 'aria-labelledby': 'compose-t', novalidate: true },
      h('div', { class: 'compose-top' },
        h('label', { class: 'compose-label', id: 'compose-t', for: 'compose-text', text: tr('Neuer Eintrag') }),
        canEdit ? kinds : h('span', { class: 'lbl', text: tr('Vorschlag') })),
      text, taskFields,
      h('div', { class: 'compose-foot' }, hint, send));

    async function submit() {
      C.to = to.value; C.due = due.value; C.where = where.value;
      const value = text.value.replace(/\s*\n\s*/g, ' ').trim();
      if (!value) { toast(tr('Schreib zuerst etwas in das Feld.'), 'error'); focusLater(text); return; }
      const body = { key: d.key, kind: C.kind, text: value };
      const other = C.kind === 'task' && C.to && C.to !== me();
      if (C.kind === 'task') {
        if (C.to) body.to = C.to;
        if (!other && C.due) body.due = C.due;
        if (other && C.where.trim()) body.where = C.where.trim();
      }
      S.focusAfter = () => focusLater('#compose-text');
      const res = await act(form, () => api.compose(body));
      if (res.ok) {
        C.text = ''; C.due = ''; C.where = '';
        text.value = ''; due.value = ''; where.value = '';
        syncCompose();
      }
    }
    form.addEventListener('submit', (e) => { e.preventDefault(); submit(); });

    S.composeEl = form;
    S.composeParts = { fTo, fDue, fWhere, taskFields, hint, send, canEdit, text };
    syncCompose();
    return form;
  }

  function syncCompose() {
    const P = S.composeParts;
    const C = S.compose;
    if (!P) return;
    const task = C.kind === 'task';
    const other = task && C.to && C.to !== me();
    P.taskFields.hidden = !task;
    P.fDue.hidden = !!other;
    P.fWhere.hidden = !other;
    P.text.placeholder = task ? (other ? tr('Was soll {name} tun?', { name: nameOf(C.to).split(' ')[0] }) : tr('Was ist zu tun?'))
      : C.kind === 'decision' ? tr('Was habt ihr entschieden?') : tr('Wie ist der Stand?');
    P.send.querySelector('.btn-text').textContent = task ? (other ? tr('Vorschlag senden') : tr('Aufgabe anlegen'))
      : C.kind === 'decision' ? tr('Entscheidung eintragen') : tr('Stand eintragen');
    let msg;
    if (!P.canEdit) msg = tr('Du bist an diesem Projekt nicht beteiligt. Du kannst einer Person eine Aufgabe vorschlagen. Sie nimmt den Vorschlag an oder lehnt ihn ab.');
    else if (other) msg = tr('Eine Aufgabe für eine andere Person wird ein Vorschlag. {name} nimmt ihn an oder lehnt ihn ab.', { name: nameOf(C.to) });
    else if (task) msg = C.to ? tr('Die Aufgabe ist danach deine.') : tr('Die Aufgabe steht danach ohne Zuständige im Projekt.');
    else if (C.kind === 'decision') msg = tr('Die Entscheidung steht danach mit dem heutigen Datum im Projekt.');
    else msg = tr('Der neue Stand steht danach mit dem heutigen Datum oben im Projekt.');
    P.hint.textContent = msg + ' ' + tr('Enter sendet.');
  }

  function taskSection(d) {
    const tasks = d.tasks || [];
    const editable = !!d.can_edit && can('task') && !d.partial;
    const cols = [
      ['open', tr('Offen'), tasks.filter((t) => !t.done && !t.doing)],
      ['doing', tr('In Arbeit'), tasks.filter((t) => !t.done && t.doing)],
      ['done', tr('Erledigt'), tasks.filter((t) => t.done).reverse()],
    ];
    const toggle = h('div', { class: 'seg seg-mini seg-view', role: 'group', 'aria-label': tr('Darstellung der Aufgaben') });
    for (const [val, word, ic] of [['board', tr('Board'), 'board'], ['list', tr('Liste'), 'list']]) {
      toggle.append(h('button', { type: 'button', class: 'seg-btn', 'aria-pressed': String(S.boardMode === val),
        onclick: () => { S.boardMode = val; store('dispatchd.board', val); renderView(true); focusLater('.seg-view [aria-pressed="true"]'); } }, icon(ic), word));
    }
    const sec = h('section', { class: 'block block-tasks', 'aria-labelledby': 'b-tasks-t', id: 'b-tasks' },
      h('div', { class: 'block-title block-title-tools' },
        h('h2', { class: 'bt-text', id: 'b-tasks-t', text: tr('Aufgaben') }),
        h('span', { class: 'lbl', text: tr('{open} offen · {doing} in Arbeit · {done} erledigt', { open: cols[0][2].length, doing: cols[1][2].length, done: d.partial ? d.done_n : cols[2][2].length }) }),
        toggle));
    if (!editable && !d.partial && d.can_edit === false) {
      sec.append(h('p', { class: 'block-hint', text: tr('Ändern können nur Beteiligte. Du siehst die Aufgaben nur.') }));
    }
    const board = h('div', { class: 'board' + (S.boardMode === 'list' ? ' is-list' : '') });
    for (const [cid, cname, items] of cols) {
      if (d.partial && cid === 'done') continue;
      const limit = cid === 'done' ? DONE_SHOWN : cid === 'open' ? OPEN_SHOWN : Infinity;
      const all = S.showAll[cid];
      const shown = all ? items : items.slice(0, limit);
      const ul = h('ul', { class: 'cards' });
      for (const t of shown) ul.append(taskCard(d, t, editable));
      if (!items.length) ul.append(h('li', { class: 'col-empty', text: cid === 'doing' ? tr('Gerade läuft nichts.') : cid === 'done' ? tr('Noch nichts erledigt.') : tr('Nichts offen.') }));
      const more = items.length > limit
        ? btn(all ? tr('Weniger zeigen') : tr('Alle {n} zeigen', { n: items.length }), { class: 'btn btn-quiet col-more', 'aria-expanded': String(!!all),
          onclick: () => { S.showAll[cid] = !all; renderView(true); focusLater('#col-' + cid + ' .col-more'); } })
        : null;
      board.append(h('section', { class: 'col col-' + cid, id: 'col-' + cid, 'aria-labelledby': 'col-' + cid + '-t' },
        h('h3', { class: 'col-head', id: 'col-' + cid + '-t' }, h('span', { text: cname }), h('span', { class: 'lbl', text: String(items.length) })),
        ul, cid === 'done' && !all && items.length > limit ? h('p', { class: 'col-note', text: tr('Die letzten {limit} von {n}.', { limit, n: items.length }) }) : null, more));
    }
    sec.append(board);
    return sec;
  }

  function taskCard(d, t, editable) {
    const due = t.done ? null : dueText(t.due);
    const tid = 'tt-' + safeId(t.ref);
    const tone = t.done ? null : (due && due.late) ? 'danger' : t.doing ? 'info' : null;
    const li = h('li', { class: 'tcard' + (t.done ? ' is-done' : ''), 'data-tone': tone, id: 'card-' + safeId(t.ref) },
      h('p', { class: 'tc-text', id: tid, text: t.text }),
      h('p', { class: 'tc-meta' },
        t.assignee ? h('span', { class: 'who' }, h('span', { class: 'kz', text: t.assignee }), ' ', nameOf(t.assignee)) : h('span', { class: 'who dim', text: tr('Niemand zuständig') }),
        dueEl(due),
        h('span', { class: 'by' }, originEl(t)),
        S.boardMode === 'list' ? tag(t.done ? tr('erledigt') : t.doing ? tr('in Arbeit') : tr('offen'), t.done ? 'tag-ok' : t.doing ? '' : 'tag-open', t.doing ? 'info' : null) : null));
    if (!editable) return li;

    const text = t.text;
    const run = (action, value) => {
      S.menuOpen = null;
      S.focusAfter = () => {
        const cards = [...S.view.querySelectorAll('.tcard')];
        const c = cards.find((x) => (x.querySelector('.tc-text') || {}).textContent === text);
        focusLater((c && c.querySelector('.tc-actions .btn')) || '#b-tasks-t');
      };
      act(li, () => api.task(d.key, t.ref, action, value)).then((res) => { if (res.ok && res.data.prompt) showPrompt(res.data.prompt, text); });
    };
    const bar = h('div', { class: 'tc-actions' });
    const B = (word, ic, action, cls) => {
      const b = btn('', { class: 'btn btn-sm' + (cls ? ' ' + cls : ''), 'aria-describedby': tid, onclick: () => run(action) });
      b.append(icon(ic), word);
      return b;
    };
    if (t.done) {
      bar.append(B(tr('Wieder öffnen'), 'undo', 'reopen'));
    } else {
      bar.append(t.doing ? B(tr('Pausieren'), 'pause', 'stop') : B(tr('Starten'), 'play', 'start'), B(tr('Erledigt'), 'done', 'done', 'btn-done'));
      // Weitere Aktionen
      const mid = 'menu-' + safeId(t.ref);
      const dueIn = h('input', { type: 'date', class: 'input input-sm', id: 'due-' + safeId(t.ref) });
      dueIn.value = t.due ? String(t.due).slice(0, 10) : '';
      const items = h('div', { class: 'menu-body', id: mid });
      items.append(btn(tr('Auftrag für Claude'), { class: 'btn btn-quiet menu-item', 'aria-describedby': tid,
        title: tr('Text für die Claude-Sitzung des Projekts, ohne den Status zu ändern'), onclick: () => run('prompt') }));
      if (t.assignee !== me()) items.append(btn(tr('Mir zuweisen'), { class: 'btn btn-quiet menu-item', 'aria-describedby': tid, onclick: () => run('assign_me') }));
      if (t.assignee) items.append(btn(tr('Zuständigkeit entfernen'), { class: 'btn btn-quiet menu-item', 'aria-describedby': tid, onclick: () => run('unassign') }));
      const dueForm = h('form', { class: 'menu-due' },
        h('label', { class: 'field-label', for: 'due-' + safeId(t.ref), text: tr('Termin') }),
        h('div', { class: 'menu-due-row' }, dueIn, btn(tr('Speichern'), { type: 'submit', class: 'btn btn-sm', 'aria-describedby': tid })));
      dueForm.addEventListener('submit', (e) => {
        e.preventDefault();
        if (!dueIn.value) { toast(tr('Wähl ein Datum oder nimm „Termin entfernen“.'), 'error'); focusLater(dueIn); return; }
        run('due', dueIn.value);
      });
      items.append(dueForm);
      if (t.due) items.append(btn(tr('Termin entfernen'), { class: 'btn btn-quiet menu-item', 'aria-describedby': tid, onclick: () => run('due', '') }));
      const det = h('details', { class: 'menu' },
        h('summary', { class: 'btn btn-sm btn-quiet menu-btn', 'aria-label': tr('Weitere Aktionen'), 'aria-describedby': tid }, icon('more'), h('span', { class: 'menu-word', text: tr('Mehr') })),
        items);
      if (S.menuOpen === t.ref) det.open = true;
      det.addEventListener('toggle', () => {
        if (det.open) {
          S.menuOpen = t.ref;
          for (const o of S.view.querySelectorAll('details.menu[open]')) if (o !== det) o.open = false;
        } else if (S.menuOpen === t.ref) S.menuOpen = null;
      });
      bar.append(det);
    }
    li.append(bar);
    return li;
  }

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const det = e.target && e.target.closest ? e.target.closest('details.menu[open]') : null;
    if (det) { det.open = false; const s = det.querySelector('summary'); if (s) s.focus(); e.stopPropagation(); return; }
    if (toastEl.classList.contains('is-on')) hideToast();
  });

  /* ---------- Team ---------- */

  function fullTasks(p) {
    const c = S.details.get(p.key);
    if (c && c.data) return { tasks: (c.data.tasks || []).filter((t) => !t.done), exact: true };
    return { tasks: p.open || [], exact: (p.open || []).length >= (p.open_n || 0) };
  }

  async function ensureDetails() {
    if (!can('project') || S.detailsLoading) return;
    const now = Date.now();
    const need = ((S.state && S.state.projects) || [])
      .filter((p) => (p.open || []).length < (p.open_n || 0))
      .filter((p) => { const c = S.details.get(p.key); return !c || now - c.at > REFRESH_MS; })
      .map((p) => p.key);
    if (!need.length) return;
    S.detailsLoading = true;
    let i = 0;
    async function worker() {
      while (i < need.length) {
        const key = need[i++];
        try { S.details.set(key, { data: await api.project(key), at: Date.now() }); } catch (e) { S.details.set(key, { data: null, at: Date.now() }); }
      }
    }
    await Promise.all([worker(), worker(), worker(), worker()]);
    S.detailsLoading = false;
    if (S.route.name === 'team') renderView(false);  // baut nur um, wenn sich Zahlen geändert haben
  }

  function workload() {
    const out = new Map();
    let exact = true;
    const today = todayKey();
    for (const p of (S.state.projects || [])) {
      const ft = fullTasks(p);
      if (!ft.exact) exact = false;
      for (const t of ft.tasks) {
        if (!t.assignee) continue;
        const w = out.get(t.assignee) || { open: 0, doing: 0, late: 0 };
        w.open += 1;
        if (t.doing) w.doing += 1;
        if (t.due && String(t.due).slice(0, 10) < today) w.late += 1;
        out.set(t.assignee, w);
      }
    }
    return { map: out, exact };
  }

  function renderTeam(force) {
    const list = people();
    const wl = workload();
    const sig = JSON.stringify(['team', list, [...wl.map], wl.exact, todayKey()]);
    if (!force && S.sigs.view === sig) { ensureDetails(); return; }
    S.sigs.view = sig;
    const cutoff = shiftDay(todayKey(), -7);
    const now = list.filter((p) => p.working_now === true).length;
    const v = S.view;
    v.textContent = '';
    v.append(viewHead(tr('Team'), (now ? trn(now, 'Eine Person arbeitet gerade.', '{n} Personen arbeiten gerade.') + ' ' : '') + tr('Wer wie viel offen hat und welche Projekte sich in den letzten 7 Tagen bewegt haben.')));
    if (!list.length) { v.append(h('p', { class: 'empty', text: tr('Noch niemand im Team.') })); return; }
    const grid = h('div', { class: 'people' });
    for (const p of list) {
      const w = wl.map.get(p.kz) || { open: 0, doing: 0, late: 0 };
      const projs = (p.projects || []).filter((x) => !x.changed || dayKey(x.changed) >= cutoff)
        .sort((a, b) => String(b.changed).localeCompare(String(a.changed)));
      const stat = (n, word, tone) => h('div', { class: 'stat', 'data-tone': n && tone ? tone : null },
        h('dt', { class: 'lbl', text: word }), h('dd', { class: 'stat-n', text: wl.exact ? String(n) : tr('mind. {n}', { n }) }));
      const ul = h('ul', { class: 'moves' });
      for (const x of projs) {
        ul.append(h('li', { class: 'move' },
          routeLink({ name: 'projekt', key: x.key }, { class: 'move-link' },
            h('span', { class: 'move-head' }, h('span', { class: 'lbl move-key', text: x.key || '' }), x.changed ? h('span', { class: 'lbl', text: when(x.changed) }) : null),
            h('span', { class: 'move-title', text: x.title || x.key })),
          x.next ? h('p', { class: 'move-next' }, h('span', { class: 'lbl move-k', text: tr('Als Nächstes') }), x.next) : null));
      }
      if (!projs.length) ul.append(h('li', { class: 'move move-none' }, h('p', { class: 'move-next', text: tr('Keine Bewegung in den letzten 7 Tagen.') })));
      grid.append(h('article', { class: 'person card' + (p.working_now === true ? ' is-live' : ''), 'data-tone': p.working_now === true ? 'ok' : null, 'aria-labelledby': 'pn-' + safeId(p.kz) },
        h('div', { class: 'card-head' }, label(p.kz, 'lbl-frame'), presence(p), p.link ? linkTag(p.link) : null),
        h('h2', { class: 'person-name', id: 'pn-' + safeId(p.kz), text: p.name }),
        h('dl', { class: 'stats', 'aria-label': tr('Auslastung') }, stat(w.open, tr('Offen'), null), stat(w.doing, tr('In Arbeit'), 'info'), stat(w.late, tr('Überfällig'), 'danger')),
        h('p', { class: 'lbl person-count', text: trn(projs.length, '1 Projekt in Bewegung', '{n} Projekte in Bewegung') }),
        ul));
    }
    v.append(grid);
    v.append(h('p', { class: 'block-hint team-note', text: wl.exact
      ? tr('Gezählt sind Aufgaben mit eingetragener zuständiger Person in allen Projekten, die du siehst.')
      : tr('Gezählt sind Aufgaben mit eingetragener zuständiger Person. Bei großen Projekten liegen nur die ersten 8 offenen Aufgaben vor, daher „mind.“.') }));
    ensureDetails();
  }
  // Verbindung zu Claude: Stufe aus den Anmeldungen je Programm und den Meldungen der Hooks (Server: connections).
  const LINK = {
    ok: { text: tr('✓ Plugin läuft'), tone: 'ok', hint: '' },
    silent: { text: tr('! Plugin still'), tone: 'warn', hint: tr('Plugin angemeldet, aber seit 7 Tagen keine Sitzung gemeldet. In Claude Code /mcp öffnen und Dispatchd prüfen, dann Geltungsbereich.') },
    app: { text: tr('! Nur Claude-App'), tone: 'warn', hint: tr('Werkzeuge im Chat gehen. Ohne Plugin in Claude Code laufen keine Hooks, nichts wird automatisch erfasst.') },
    expired: { text: tr('✕ Anmeldung abgelaufen'), tone: 'danger', hint: tr('In Claude die Verbindung zu Dispatchd neu anmelden.') },
    none: { text: tr('✕ Nicht verbunden'), tone: 'danger', hint: tr('Einladung schicken, dann Plugin in Claude Code einrichten.') },
  };
  function linkTag(level) { const l = LINK[level] || LINK.none; return h('span', { class: 'tag tag-link', 'data-tone': l.tone, title: l.hint || null, text: l.text }); }
  function presence(p, small) {
    if (p.working_now === true) return h('span', { class: 'presence is-live' + (small ? ' is-small' : ''), 'data-tone': 'ok' }, h('span', { class: 'live-dot', 'aria-hidden': 'true' }), h('span', { class: 'lbl', text: tr('arbeitet gerade') }));
    if (p.working_now === false) return h('span', { class: 'presence' + (small ? ' is-small' : '') }, h('span', { class: 'lbl lbl-dim', text: tr('keine Sitzung') }));
    return null;
  }

  /* ---------- Aktivität ---------- */

  const KINDS = {
    done: { word: tr('Erledigt'), icon: 'done', cls: 'k-done', tone: 'ok' },
    new: { word: tr('Neu offen'), icon: 'new', cls: 'k-new', tone: 'warn' },
    decision: { word: tr('Entschieden'), icon: 'decision', cls: 'k-decision', tone: 'info' },
    project_new: { word: tr('Angelegt'), icon: 'project_new', cls: 'k-project', tone: 'clay' },
    stand: { word: tr('Stand'), icon: 'activity', cls: 'k-stand' },
  };

  function eventItem(it, withDay) {
    const k = KINDS[it.kind] || { word: it.kind, icon: 'new', cls: '' };
    const w = it.who || {};
    return h('li', { class: 'event ' + k.cls, 'data-tone': k.tone || null },
      h('time', { class: 'ev-time lbl', datetime: it.time, text: withDay ? when(it.time) : hm(it.time) }),
      h('span', { class: 'kind' }, icon(k.icon), h('span', { text: k.word })),
      h('p', { class: 'ev-text' }, it.text,
        w.kz || w.name ? h('span', { class: 'hand lbl', text: tr('von {who}', { who: whoWord(w.kz, w.via, w.name) }) }) : null));
  }

  function renderAktivitaet(force) {
    const items = (S.state.timeline || []).slice().sort((a, b) => String(b.time).localeCompare(String(a.time)));
    const sig = JSON.stringify(['akt', items, todayKey()]);
    if (!force && S.sigs.view === sig) return;
    S.sigs.view = sig;
    const v = S.view;
    v.textContent = '';
    v.append(viewHead(tr('Aktivität'), tr('Was sich in den Projekten getan hat und von wem.')));
    if (!items.length) { v.append(h('p', { class: 'empty', text: tr('Noch nichts passiert.') })); return; }

    const days = [];
    for (const it of items) {
      const k = dayKey(it.time);
      let d = days[days.length - 1];
      if (!d || d.key !== k) { d = { key: k, projects: [] }; days.push(d); }
      let pr = d.projects.find((x) => x.key === it.key);
      if (!pr) { pr = { key: it.key, title: it.title, items: [] }; d.projects.push(pr); }
      pr.items.push(it);
    }
    const ol = h('ol', { class: 'days' });
    for (const d of days) {
      const n = d.projects.reduce((s, p) => s + p.items.length, 0);
      const groups = h('div', { class: 'day-groups' });
      for (const pr of d.projects) {
        const ev = h('ol', { class: 'events' });
        for (const it of pr.items) ev.append(eventItem(it, false));
        groups.append(h('section', { class: 'tl-proj', 'aria-label': pr.title || pr.key },
          h('h3', { class: 'tl-proj-title' }, projectLink(pr.key, pr.title || pr.key, 'plink'), h('span', { class: 'key', text: pr.key })),
          ev));
      }
      ol.append(h('li', { class: 'day' },
        h('div', { class: 'day-head' }, h('h2', { class: 'day-title', text: dayTitle(d.key) }),
          h('span', { class: 'lbl', text: dateOnly.format(new Date(d.key + 'T12:00:00Z')) + '\n' + trn(n, '{n} Eintrag', '{n} Einträge') })),
        groups));
    }
    v.append(ol);
  }

  /* ---------- Verwaltung ---------- */

  function renderVerwaltung(force) {
    if (!isAdmin()) { go({ name: 'arbeit' }); return; }
    if (!S.sigs.admShell) {
      S.sigs.admShell = 'x';
      S.sigs.admin = null;
      S.view.textContent = '';
      const body = h('div', { class: 'sec-body' });
      S.view.append(viewHead(tr('Verwaltung'), tr('Personen, Geräte und die Verbindung zu Claude.')), body);
      S.adm = { body };
    }
    renderAdmin(force);
  }

  function renderAdmin(force) {
    if (!S.adm || S.route.name !== 'verwaltung') return;
    const { body } = S.adm;
    const a = S.admin;
    const sig = JSON.stringify([a, S.confirmLock, [...S.invites], [...S.busy]]);
    if (!force && S.sigs.admin === sig) return;
    S.sigs.admin = sig;
    // Formular-Eingaben erhalten
    const kzIn = body.querySelector('#new-kz');
    const nameIn = body.querySelector('#new-name');
    const draft = { kz: kzIn ? kzIn.value : '', name: nameIn ? nameIn.value : '' };
    body.textContent = '';
    if (!a) {
      body.append(h('p', { class: 'empty', text: S.adminError ? tr('Die Verwaltung konnte nicht geladen werden.') : tr('Wird geladen …') }));
      return;
    }

    // Personen
    const pBlock = h('div', { class: 'block' }, h('h2', { class: 'block-title', text: tr('Personen') }));
    const ul = h('ul', { class: 'group admin-people' });
    for (const p of a.people || []) {
      const busy = S.busy.has('p:' + p.kz);
      const confirming = S.confirmLock === p.kz;
      const actions = h('div', { class: 'row-actions' });
      if (confirming) {
        actions.append(h('p', { class: 'confirm-q', text: tr('{name} sperren? Die Geräte verlieren den Zugang.', { name: p.name }) }),
          btn(tr('Sperren'), { class: 'btn btn-danger', disabled: busy, onclick: () => setActive(p, false) }),
          btn(tr('Abbrechen'), { class: 'btn btn-quiet', disabled: busy, onclick: () => { S.confirmLock = null; renderAdmin(true); focusLater('#lock-' + p.kz); } }));
      } else {
        actions.append(
          btn(tr('Einladung erzeugen'), { class: 'btn', disabled: busy || !p.active, onclick: () => invite(p) }),
          p.active
            ? btn(tr('Sperren'), { class: 'btn btn-quiet', id: 'lock-' + p.kz, disabled: busy, onclick: () => { S.confirmLock = p.kz; renderAdmin(true); } })
            : btn(tr('Freigeben|person'), { class: 'btn btn-quiet', id: 'lock-' + p.kz, disabled: busy, onclick: () => setActive(p, true) }));
      }
      const li = h('li', { class: 'row row-admin' + (p.active ? '' : ' is-off'), 'data-tone': p.active ? null : 'danger' },
        h('div', { class: 'row-main' },
          h('p', { class: 'row-title' }, h('span', { class: 'kz', text: p.kz }), ' ', p.name,
            p.role === 'admin' ? tag(tr('verwaltet'), 'tag-dim') : null,
            !p.active ? tag(tr('gesperrt'), 'tag-no', 'danger') : null),
          h('p', { class: 'row-meta' },
            h('span', { text: trn(p.devices || 0, '{n} Gerät', '{n} Geräte') }),
            h('span', { text: p.last_seen ? tr('zuletzt da {when}', { when: when(p.last_seen) }) : tr('noch nie angemeldet') })),
          // Signal: Kommt aus Claude etwas an? Stille fällt hier auf, nicht beim Kollegen.
          h('p', { class: 'row-meta signal' }, linkTag((p.link || {}).level),
            (LINK[(p.link || {}).level] || LINK.none).hint ? h('span', { text: (LINK[(p.link || {}).level] || LINK.none).hint }) : null),
          h('p', { class: 'row-meta signal' },
            h('span', { text: p.link && p.link.code_at ? tr('Claude Code zuletzt angemeldet {when}', { when: when(p.link.code_at) }) : tr('Claude Code nie angemeldet') }),
            h('span', { text: p.link && p.link.app_at ? tr('Claude-App zuletzt angemeldet {when}', { when: when(p.link.app_at) }) : tr('Claude-App nie angemeldet') })),
          h('p', { class: 'row-meta signal' },
            h('span', { text: p.claude_seen ? tr('Plugin zuletzt {when}', { when: when(p.claude_seen) }) : tr('Plugin noch nie gemeldet') }),
            p.sessions_14d ? h('span', { text: tr('{done} von {total} Sitzungen eingetragen (14 Tage)', { done: p.reported_14d, total: p.sessions_14d }) }) : null,
            p.direct_14d ? h('span', { text: trn(p.direct_14d, '{n} Roadmap-Änderung aus Claude (14 Tage)', '{n} Roadmap-Änderungen aus Claude (14 Tage)') }) : null,
            h('span', { text: p.git_seen ? tr('Roadmap zuletzt geändert {when}', { when: when(p.git_seen) }) : tr('keine Roadmap-Änderung in git') }))),
        actions);
      ul.append(li);
      const link = S.invites.get(p.kz);
      if (link) {
        const code = h('code', { class: 'secret', text: link });
        ul.append(h('li', { class: 'invite', role: 'group', 'aria-label': tr('Einladung für {name}', { name: p.name }) },
          h('div', { class: 'card-head' }, label(tr('Einladung {kz}', { kz: p.kz }), 'lbl-frame'), label(tr('Nur jetzt sichtbar'))),
          h('p', { class: 'invite-hint', text: tr('Schick diesen Link an {name}. Er gilt 7 Tage und ist nur einmal nutzbar. Nach dem Schließen ist er hier nicht mehr zu sehen.', { name: p.name }) }),
          h('div', { class: 'copy-line' }, code, copyBtn(() => link, tr('Einladungs-Link')),
            btn(tr('Schließen'), { class: 'btn btn-quiet', onclick: () => { S.invites.delete(p.kz); renderAdmin(true); } }))));
      }
    }
    pBlock.append(ul);
    body.append(pBlock);

    // Person anlegen
    const kz = h('input', { id: 'new-kz', class: 'input input-kz', name: 'kz', required: true, maxlength: 8, autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', placeholder: 'AB' });
    const nm = h('input', { id: 'new-name', class: 'input', name: 'name', required: true, maxlength: 80, autocomplete: 'off', placeholder: 'Mara Klein' });
    kz.value = draft.kz;
    nm.value = draft.name;
    const addBusy = S.busy.has('add');
    const form = h('form', { class: 'add-form', 'aria-labelledby': 'add-t' },
      h('div', { class: 'field' }, h('label', { class: 'field-label', for: 'new-kz', text: tr('Kürzel') }), kz),
      h('div', { class: 'field field-grow' }, h('label', { class: 'field-label', for: 'new-name', text: tr('Name') }), nm),
      btn(addBusy ? tr('Wird angelegt …') : tr('Person anlegen'), { type: 'submit', class: 'btn btn-ink', disabled: addBusy }));
    form.addEventListener('submit', (e) => { e.preventDefault(); addPerson(kz.value.trim().toUpperCase(), nm.value.trim()); });
    body.append(h('div', { class: 'block' }, h('h2', { class: 'block-title', id: 'add-t', text: tr('Person anlegen') }), form));

    // Claude verbinden
    const c = a.connect || {};
    const json = JSON.stringify(c.managed_settings || {}, null, 2);
    const conn = h('div', { class: 'connect card' },
      h('div', { class: 'card-head' }, label(tr('Claude verbinden'), 'lbl-frame'), label(tr('3 Angaben'))),
      h('p', { class: 'connect-intro', text: tr('Diese Angaben braucht Claude, damit Sitzungen an Dispatchd melden. Du trägst sie einmal für alle ein.') }),
      h('dl', { class: 'connect-list' },
        connectItem(tr('Connector-Adresse'), h('code', { class: 'secret', text: c.connector_url || '' }), () => c.connector_url || ''),
        connectItem(tr('Connector-Name'), h('code', { class: 'secret', text: c.connector_name || '' }), () => c.connector_name || ''),
        connectItem(tr('Verwaltete Einstellungen'), h('pre', { class: 'json', tabindex: '0', 'aria-label': tr('Verwaltete Einstellungen als JSON') }, h('code', { text: json })), () => json)));
    body.append(h('div', { class: 'block' }, h('h2', { class: 'block-title', text: tr('Claude verbinden') }), conn));

    // Protokoll
    const audit = (a.audit || []).slice().sort((x, y) => String(y.ts).localeCompare(String(x.ts)));
    const aBlock = h('div', { class: 'block' }, h('h2', { class: 'block-title', text: tr('Letzte Vorgänge') }));
    if (!audit.length) aBlock.append(h('p', { class: 'empty', text: tr('Noch keine Vorgänge.') }));
    else {
      const tbody = h('tbody');
      for (const r of audit) {
        const okRes = /^(ok|granted|on|off)$/.test(String(r.result || ''));
        tbody.append(h('tr', { class: okRes ? null : 'is-bad', 'data-tone': /^rejected/.test(String(r.result || '')) ? 'danger' : null },
          h('td', { 'data-k': tr('Zeit') }, h('time', { datetime: r.ts, text: when(r.ts) })),
          h('td', { 'data-k': tr('Wer'), class: 'mono', text: r.actor || '' }),
          h('td', { 'data-k': tr('Vorgang'), class: 'mono', text: r.action || '' }),
          h('td', { 'data-k': tr('Ziel|audit'), class: 'mono', text: r.target || '–' }),
          h('td', { 'data-k': tr('Ergebnis'), class: 'mono res', text: r.result || '' })));
      }
      aBlock.append(h('div', { class: 'table-wrap' }, h('table', { class: 'audit' },
        h('caption', { class: 'sr-only', text: tr('Protokoll der letzten Vorgänge') }),
        h('thead', null, h('tr', null, ['Zeit', 'Wer', 'Vorgang', 'Ziel|audit', 'Ergebnis'].map((x) => h('th', { scope: 'col', text: tr(x) })))),
        tbody)));
    }
    body.append(aBlock);
  }
  function connectItem(k, valueEl, get) {
    return h('div', { class: 'connect-item' }, h('dt', { text: k }), h('dd', null, valueEl, copyBtn(get, k)));
  }

  async function adminCall(fn, busyKey, okText) {
    S.busy.add(busyKey);
    renderAdmin(true);
    const res = await call(fn);
    S.busy.delete(busyKey);
    if (!res.ok && res.data.status === 401) { showGate(); return res; }
    if (res.ok && okText) toast(res.data.message || okText);
    if (!res.ok) toast(res.data.message || tr('Das hat nicht geklappt. Versuch es noch einmal.'), 'error');
    return res;
  }
  async function invite(p) {
    const res = await adminCall(() => api.adminInvite(p.kz), 'p:' + p.kz, null);
    if (res.ok && res.data.link) {
      S.invites.set(p.kz, res.data.link);
      toast(tr('Einladung für {name} erzeugt. Der Link steht unter der Person.', { name: p.name }));
    }
    renderAdmin(true);
  }
  async function setActive(p, active) {
    const res = await adminCall(() => api.adminActive(p.kz, active), 'p:' + p.kz, active ? tr('{name} ist freigegeben.', { name: p.name }) : tr('{name} ist gesperrt.', { name: p.name }));
    if (res.ok) S.confirmLock = null;
    await loadAdmin();
    renderAdmin(true);
    focusLater('#lock-' + p.kz);
  }
  async function addPerson(kz, name) {
    if (!kz || !name) { toast(tr('Bitte Kürzel und Name eintragen.'), 'error'); return; }
    const res = await adminCall(() => api.adminPerson(kz, name), 'add', tr('{name} ist angelegt. Erzeuge jetzt eine Einladung.', { name }));
    if (res.ok) {
      const a = document.getElementById('new-kz');
      const b = document.getElementById('new-name');
      if (a) a.value = '';
      if (b) b.value = '';
    }
    await loadAdmin();
    renderAdmin(true);
  }

  /* ---------- Sonderzustände ---------- */

  function showGate() {
    hideToast();
    S.built = false;
    S.sigs = {};
    S.composeEl = null;
    nav.textContent = '';
    app.textContent = '';
    app.append(h('section', { class: 'gate', 'aria-labelledby': 'gate-t' },
      h('div', { class: 'card-head' }, label(tr('Zugang'), 'lbl-frame'), label(tr('nicht angemeldet'))),
      h('h1', { class: 'gate-title', id: 'gate-t', text: tr('Dieses Gerät ist nicht angemeldet.') }),
      h('p', { class: 'gate-text', text: tr('Öffne auf diesem Gerät den Einladungs-Link, den du bekommen hast. Hast du keinen, frag die Person, die Dispatchd bei euch verwaltet.') }),
      btn(tr('Erneut prüfen'), { class: 'btn btn-ink', onclick: () => load(true, true) })));
  }
  function showError(e) {
    app.textContent = '';
    app.append(h('section', { class: 'gate', 'aria-labelledby': 'gate-t', role: 'alert' },
      h('div', { class: 'card-head' }, label(tr('Fehler'), 'lbl-frame'), label(tr('keine Daten'))),
      h('h1', { class: 'gate-title', id: 'gate-t', text: tr('Die Übersicht konnte nicht geladen werden.') }),
      h('p', { class: 'gate-text', text: (e && e.message) || tr('Der Server antwortet gerade nicht. Prüfe die Verbindung und versuch es noch einmal.') }),
      btn(tr('Noch einmal laden'), { class: 'btn btn-ink', onclick: () => load(true, true) })));
  }

  /* ---------- Laden ---------- */

  async function loadAdmin() {
    if (!isAdmin()) { S.admin = null; return; }
    try { S.admin = await api.admin(); S.adminError = false; } catch (e) { S.adminError = true; }
  }

  // fresh: auch wenn gerade schon geladen wird, danach noch einmal (nach eigenen Änderungen).
  async function load(manual, fresh) {
    if (S.loadP) {
      await S.loadP;
      if (!fresh) return;
    }
    S.loadP = doLoad(manual);
    try { await S.loadP; } finally { S.loadP = null; }
  }

  async function doLoad(manual) {
    S.loading = true;
    if (S.built) renderStatus();
    try {
      const wantProject = S.route.name === 'projekt' && can('project');
      const [st] = await Promise.all([api.state(), wantProject ? loadProjectQuiet() : null]);
      S.state = st;
      S.lastLoad = new Date();
      S.loadFailed = false;
      await loadAdmin();
      render();
    } catch (e) {
      if (e && e.status === 401) { S.loading = false; showGate(); return; }
      S.loadFailed = true;
      if (!S.built) showError(e);
      else if (manual) toast(tr('Aktualisieren hat nicht geklappt. Versuch es gleich noch einmal.'), 'error');
    }
    S.loading = false;
    if (S.built) renderStatus();
  }
  async function loadProjectQuiet() {
    const P = S.project;
    if (!P) return;
    const key = P.key;
    try {
      const d = await api.project(key);
      if (S.project && S.project.key === key) { S.project.data = d; S.project.error = null; }
    } catch (e) {
      if (e && e.status === 401) throw e;
      if (S.project && S.project.key === key && e && e.status === 404) S.project.error = { status: 404, message: e.message || tr('Dieses Projekt gibt es nicht.') };
    }
  }

  function render() {
    const st = S.state;
    const brand = st.brand || 'Dispatchd';
    document.title = brand;
    const be = document.getElementById('brand');
    if (be) be.textContent = brand;
    const fb = document.getElementById('foot-brand');
    if (fb) fb.textContent = brand;
    if (!S.built) {
      buildShell();
      setRoute(S.route, false);
    }
    renderStatus();
    renderNav();
    renderView(false);
  }

  function schedule() {
    clearInterval(S.timer);
    S.timer = setInterval(() => { if (document.visibilityState === 'visible' && !S.acting) load(false); }, REFRESH_MS);
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && S.lastLoad && Date.now() - S.lastLoad.getTime() > REFRESH_MS) load(false);
  });

  /* ---------- Darstellung: Hell/Dunkel und Hervorheben ---------- */

  const root = document.documentElement;
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  let prefsEl = null;
  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ohne Speicher gilt die Wahl nur bis zum Neuladen */ } }
  function stored(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function effectiveTheme() {
    const t = root.getAttribute('data-theme');
    if (t === 'light' || t === 'dark') return t;
    return mq && mq.matches ? 'dark' : 'light';
  }
  function buildPrefs() {
    const host = document.querySelector('.bar-in');
    if (!host) return;
    prefsEl = h('div', { class: 'prefs' });
    const seg = h('div', { class: 'seg seg-mini', role: 'group', 'aria-label': tr('Farbschema') });
    for (const [val, word, ic] of [['light', tr('Hell'), 'sun'], ['dark', tr('Dunkel'), 'moon']]) {
      const b = h('button', { type: 'button', class: 'seg-btn pref-btn', 'data-theme-val': val, 'aria-label': word, title: word }, icon(ic), h('span', { class: 'pref-word', text: word }));
      b.addEventListener('click', () => { root.setAttribute('data-theme', val); store('dispatchd.theme', val); syncPrefs(); });
      seg.append(b);
    }
    /* Wichtiges ist immer farbig hervorgehoben (data-highlight="on" setzt theme.js fest). Wählbar ist nur Hell oder Dunkel. */
    prefsEl.append(seg);
    host.append(prefsEl);
    if (mq) {
      if (mq.addEventListener) mq.addEventListener('change', syncPrefs);
      else if (mq.addListener) mq.addListener(syncPrefs);
    }
    syncPrefs();
  }
  function syncPrefs() {
    if (!prefsEl) return;
    const t = effectiveTheme();
    for (const b of prefsEl.querySelectorAll('[data-theme-val]')) b.setAttribute('aria-pressed', String(b.getAttribute('data-theme-val') === t));
  }

  /* ---------- Start ---------- */

  if (stored('dispatchd.board') === 'list') S.boardMode = 'list';
  if (!ARTIFACT) {
    let r = null;
    try { r = parseHash(location.hash); } catch (e) { r = null; }
    S.route = r || { name: 'arbeit' };
    if (!location.hash) { try { history.replaceState(null, '', '#arbeit'); } catch (e) { /* egal */ } }
  }
  if (S.route.name === 'projekt') S.project = { key: S.route.key, data: null, error: null };
  buildPrefs();
  load(false);
  schedule();
})();
