'use strict';
/* The common structure of every screen: the side menu, "Go anywhere" (Ctrl+K), the keyboard shortcuts and short messages.
 *
 * The portal (portal.js) draws the side menu into its page. A page that is not rebuilt yet only includes this file and shell.css: it
 * gets the same menu behind a Menu button, the same search and the same keys, and is otherwise left exactly as it was.
 * What a person sees comes from the server (/app/menu, /app/search), never from here. Values go in through textContent only. */
window.VTShell = (() => {
  // ---------------------------------------------------------------- small helpers
  const SVG = 'http://www.w3.org/2000/svg';
  const ICONS = {
    home: ['M3 11l9-7 9 7v9H3z'], chart: ['M4 20V10M10 20V4M16 20v-8M22 20H2'],
    truck: ['M2 6h12v11H2zM14 10h4l4 4v3h-8z', [7, 18, 2], [18, 18, 2]], rupee: ['M6 4h12M6 9h12M9 4c6 0 6 9 0 9H6l8 8'], check: ['M4 12l5 5L20 6'],
    bag: ['M5 8h14l1 13H4zM9 8a3 3 0 016 0'], brush: ['M4 4h13v5H4zM17 6h3v6h-9v3M9 15h4v6H9z'], clock: [[12, 12, 9], 'M12 7v5l3 2'],
    box: ['M12 3l9 5v9l-9 5-9-5V8zM3 8l9 5 9-5M12 13v9'], gear: ['M4 7h9M17 7h3M4 17h3M11 17h9', [15, 7, 2], [9, 17, 2]],
    lock: ['M6 11h12v9H6zM9 11V8a3 3 0 016 0v3'], down: ['M6 9l6 6 6-6'], eye: ['M2 12c3-5 6.500-7 10-7s7 2 10 7c-3 5-6.500 7-10 7s-7-2-10-7z', [12, 12, 3]], search: [[11, 11, 7], 'M16 16l5 5'], menu: ['M4 6h16M4 12h16M4 18h16'], link: ['M14 4h6v6M20 4l-9 9M18 14v6H4V6h6'],
  };
  function el(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? '' : v);
    }
    node.append(...kids.flat().filter((x) => x != null && x !== false));
    return node;
  }
  function icon(name, size = 19) {
    const svg = document.createElementNS(SVG, 'svg');
    const attrs = { 'aria-hidden': 'true', width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
      'stroke-width': '1.9', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
    for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
    for (const part of ICONS[name] || ICONS.link) {
      const shape = document.createElementNS(SVG, typeof part === 'string' ? 'path' : 'circle');
      if (typeof part === 'string') shape.setAttribute('d', part);
      else ['cx', 'cy', 'r'].forEach((k, i) => shape.setAttribute(k, part[i]));
      svg.append(shape);
    }
    return svg;
  }
  // Shown to the admin only, while the revamp goes on: this screen still has its old design (app/shell.py, REDESIGNED).
  const LOCKED = 'Not redesigned yet. It opens and works as before.';
  const lock = (size = 15) => el('span', { class: 'vs-lock', role: 'img', 'aria-label': 'Not redesigned yet', title: LOCKED }, icon('lock', size));
  const kbd = (text) => el('kbd', { class: 'vs-kbd', 'aria-hidden': 'true', text });
  const visible = (node) => !!(node && node.isConnected && node.getClientRects().length);
  const isTyping = (node) => !!node && (node.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(node.tagName || ''));

  // ---------------------------------------------------------------- state
  // portal: { open(url) -> true when the portal showed it itself, extra: [{ title, note, run }] } - empty on the pages not rebuilt yet
  const st = { menu: [], name: '', role: '', links: [], portal: null, ready: false, loading: false, early: null };
  const token = () => { try { return sessionStorage.getItem('vt_token'); } catch { return null; } };
  async function get(path) {
    const res = await fetch(path, { headers: { Accept: 'application/json', Authorization: 'Bearer ' + token() } });
    if (!res.ok) throw new Error('Request failed (' + res.status + ')');
    return res.json();
  }
  async function load() {
    Object.assign(st, { loading: true, early: null });
    try {
      const m = await get('/app/menu');
      Object.assign(st, { menu: m.modules, name: m.name, role: m.role, ready: true });
      const early = st.early;
      if (early) setTimeout(early);      // after whoever asked for the menu has drawn the screen
    } finally { Object.assign(st, { loading: false, early: null }); }
    return st.menu;
  }
  const moduleOf = (key) => st.menu.find((m) => m.key === key);
  const canOrder = () => st.menu.some((m) => m.screens.some((x) => x.url === '/#o2d/shop'));

  // ---------------------------------------------------------------- short messages
  let toastTimer = null;
  function toast(text) {
    let box = document.getElementById('vsToast');
    if (!box) { box = el('div', { id: 'vsToast', class: 'vs-toast', role: 'status' }); document.body.append(box); }
    (topDialog() || document.body).append(box);      // over an open window too
    box.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.textContent = ''; }, 4500);
  }

  // ---------------------------------------------------------------- windows
  const topDialog = () => Array.from(document.querySelectorAll('dialog[open]')).pop();
  function windowOf(cls, label, ...kids) {
    const dlg = el('dialog', { class: 'vs-dialog ' + cls, 'aria-label': label }, ...kids);
    dlg.addEventListener('close', () => dlg.remove());
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });     // a click outside closes it
    document.body.append(dlg);
    dlg.showModal();
    return dlg;
  }
  const closeOurs = () => document.querySelectorAll('dialog.vs-dialog[open]').forEach((d) => d.close());

  // ---------------------------------------------------------------- leaving a page: never throw away something half typed
  const touched = new Map();      // box -> what was in it before the person typed
  document.addEventListener('focusin', (e) => { if (isTyping(e.target) && !touched.has(e.target)) touched.set(e.target, e.target.value); }, true);
  const isSearchBox = (x) => x.type === 'search' || /search|filter|query/i.test([x.id, x.name, x.placeholder, x.className, x.getAttribute('aria-label')].join(' '));
  function unsaved() {
    for (const [box, before] of touched) {
      if (!box.isConnected) { touched.delete(box); continue; }
      if (/^(text|number|tel|email|url|textarea)$/.test(box.type) && !box.readOnly && visible(box) && !isSearchBox(box) &&
          !box.closest('.vs-dialog, .login-screen, .fbar, [class*="filter"], [id*="ilter"]') && box.value.trim() && box.value !== before) return box;
    }
    return null;
  }
  function confirmLeave() {
    const box = unsaved();
    if (!box) return Promise.resolve(true);
    return new Promise((resolve) => {
      let leave = false;
      const stay = el('button', { type: 'button', class: 'vs-btn vs-primary', text: 'Stay here', onclick: () => dlg.close() });
      const go = el('button', { type: 'button', class: 'vs-btn', id: 'vsLeave', text: 'Leave', onclick: () => { leave = true; dlg.close(); } });
      const dlg = windowOf('vs-small', 'Leave this screen?', el('div', { class: 'vs-pad' }, el('h2', { class: 'vs-h', text: 'Leave this screen?' }),
        el('p', { class: 'vs-p', text: 'What you typed here is not saved yet.' }), el('div', { class: 'vs-acts' }, stay, go)));
      stay.focus();
      // Staying: the browser has already put the cursor back where it was; only if it was nowhere, the unsaved box gets it.
      dlg.addEventListener('close', () => { if (!leave && document.activeElement === document.body) box.focus(); resolve(leave); });
    });
  }

  // ---------------------------------------------------------------- going somewhere
  async function open(url) {
    closeOurs();
    if (!(await confirmLeave())) return;
    touched.clear();
    if (st.portal && st.portal.open(url)) return;
    const to = new URL(url, location.href);
    if (to.origin === location.origin && to.pathname === location.pathname && to.hash && !st.portal) {
      if (location.hash !== to.hash) location.hash = to.hash;
      openPart();
    } else location.assign(to.href);
  }
  function newOrder() {
    if (!canOrder()) return toast('You do not have the Shop screen, so you cannot place orders.');
    const form = document.querySelector('form[data-new-order]');
    if (form) form.dispatchEvent(new Event('neworder'));      // a screen that has folded its form away opens it again
    if (st.portal && visible(form) && !topDialog()) return firstEmpty(form).focus();      // already there: nothing typed is lost
    try { localStorage.removeItem('vt_entry_shut'); } catch { /* nothing was remembered */ }      // portal-shop.js: the form opens, even if it was folded away
    return open('/#o2d/shop');
  }
  function openSlot(digit) {
    const m = st.menu.find((x) => x.slot === digit);
    if (m) open(m.url); else toast('There is nothing for you on Alt ' + digit + '.');
  }

  // ---------------------------------------------------------------- the pages not rebuilt yet: open them on the part the address names
  // The page's own button is pressed, and only when it shows, so the page's own rights decide.
  const BUTTONS = {
    '/payments/': { txn: '#payTabTxn', exp: '#payTabExp', ch: '#payTabCh' },
    '/decor/': (part) => `#tabBar [data-tab="${part}"]`,
    '/attendance/dashboard.html': (part) => '#t-' + part,
  };
  function pressPart(part, rest) {
    if (location.pathname === '/sales/') {
      const pick = document.getElementById('adminViewSwitcher');
      if (!visible(document.getElementById('appScreen')) || !pick.options.length) return false;
      if (Array.from(pick.options).some((o) => o.value === part) && pick.value !== part) window.adminSwitchView(part);
      if (rest) { document.getElementById('topbar_searchDcNo').value = rest; window.topbarSearch(); }
      return true;
    }
    const map = BUTTONS[location.pathname];
    const button = map && document.querySelector(typeof map === 'function' ? map(part) : map[part] || 'never');
    if (!visible(button)) return false;
    button.click();
    return true;
  }
  let waiting = null;
  function openPart() {
    clearInterval(waiting);
    const [part, ...rest] = location.hash.slice(1).split('/');
    if (!/^[a-z_]+$/.test(part)) return;
    let word = '';
    try { word = decodeURIComponent(rest.join('/')); } catch { /* a mangled address: open the part only */ }
    const until = Date.now() + 15000;      // the page signs itself in first
    waiting = setInterval(() => { if (pressPart(part, word) || Date.now() > until) clearInterval(waiting); }, 120);
  }

  // ---------------------------------------------------------------- the side menu
  function link(url, cls, props, ...kids) {
    return el('a', { href: url, class: cls, ...props, onclick: (e) => {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;      // a new tab stays a new tab
      e.preventDefault(); open(url);
    } }, ...kids);
  }
  // `part`: the address of the screen open now, for a module whose screens are listed under its name (app/shell.py, "sub").
  function side(current, part) {
    const box = el('div', { class: 'vs-side', role: 'navigation', 'aria-label': 'Main menu' },
      el('div', { class: 'vs-brand' }, el('b', { text: 'VT' }), 'Code Blue'));
    let group = '';
    for (const m of st.menu) {
      if (m.group !== group) { group = m.group; box.append(el('small', { text: group })); }
      box.append(link(m.url, 'vs-item' + (m.key === current ? ' on' : '') + (m.locked ? ' vs-old' : ''), { id: m.key === 'home' ? 'homeBtn' : null, 'data-module': m.key,
        'aria-current': m.key === current ? 'page' : null }, icon(m.icon), el('span', { text: m.title }), m.locked ? lock() : null, kbd('Alt ' + m.slot)));
      if (m.sub && m.screens.length > 1 && (m.key === current || part === 'all')) {
        box.append(el('div', { class: 'vs-subs', role: 'group', 'aria-label': m.title }, m.screens.map((x) => link(x.url, 'vs-sub' + (x.url === part ? ' on' : ''), { 'aria-current': x.url === part ? 'page' : null }, x.title, x.locked ? lock(13) : null))));
      }
    }
    if (st.links.length) box.append(el('small', { text: 'Links' }), ...st.links.map((l) => link(l.url, 'vs-item', {}, icon('link'), el('span', { text: l.name }))));
    if (!st.portal) box.append(el('div', { class: 'vs-who' }, el('div', { class: 'vs-name', text: st.name }), el('div', { class: 'vs-role', text: st.role.replace(/_/g, ' ') })));      // the portal shows the person at the top right
    return box;
  }
  function drawer(current) {
    closeOurs();
    const dlg = windowOf('vs-drawer', 'Menu', side(current, 'all'));
    (dlg.querySelector('.on') || dlg.querySelector('a')).focus();
  }

  // ---------------------------------------------------------------- the revamp so far (admin): every screen, done or still locked
  const pieces = () => st.menu.flatMap((m) => m.screens.length ? m.screens : [m]);
  const progress = () => { const all = pieces(); return { done: all.filter((x) => !x.locked).length, all: all.length }; };
  function revamp() {
    closeOurs();
    const row = (x, sub) => link(x.url, 'vs-row vs-rev' + (x.locked ? ' vs-old' : ''), {}, x.locked ? lock(17) : el('span', { class: 'vs-done', role: 'img', 'aria-label': 'Redesigned' }, icon('check', 17)),
      el('span', { text: sub ? x.title : 'The whole screen' }));
    const n = progress();
    const close = el('button', { type: 'button', class: 'vs-btn vs-primary', text: 'Close', onclick: () => dlg.close() });
    const dlg = windowOf('vs-palette', 'Redesign so far', el('div', { class: 'vs-pad' }, el('h2', { class: 'vs-h', text: 'Redesign so far: ' + n.done + ' of ' + n.all + ' screens' }),
      el('p', { class: 'vs-p', text: 'A locked screen still has its old design. It opens and works as before.' }),
      el('div', { class: 'vs-revlist' }, st.menu.map((m) => el('section', {}, el('h3', { class: 'vs-h3', text: m.title }), m.screens.length ? m.screens.map((x) => row(x, true)) : row(m)))),
      el('div', { class: 'vs-acts' }, close)));
    close.focus();
  }

  // ---------------------------------------------------------------- go anywhere
  // Every word typed must start a word of the choice, so "pay exp" finds Payments: Regular expenses.
  const split = (text) => text.toLowerCase().split(/[\s,:·.()/-]+/).filter(Boolean);
  const matches = (typed, text) => { const words = split(text); return split(typed).every((t) => words.some((w) => w.startsWith(t))); };
  function places() {
    const out = [];
    if (canOrder()) out.push({ title: 'New order', note: 'F8', run: newOrder });
    for (const m of st.menu) {
      out.push({ title: m.title, note: m.key === 'home' ? 'Screen' : m.note, run: () => open(m.url), locked: m.locked });
      for (const x of m.screens) out.push({ title: m.title + ': ' + x.title, note: 'Screen', run: () => open(x.url), locked: x.locked });
    }
    for (const l of st.links) out.push({ title: l.name, note: 'Link', run: () => open(l.url) });
    if (st.role === 'admin') out.push({ title: 'Redesign so far', note: 'What is done and what is left', run: revamp });
    out.push({ title: 'All keys', note: 'F1', run: help }, { title: 'Mark attendance', note: 'Check in or out', run: () => open('/attendance/') });
    return out.concat((st.portal && st.portal.extra) || []);
  }
  function palette() {
    if (!st.ready) return;
    closeOurs();
    const all = places();
    let shown = [], at = 0, timer = null, asked = 0, hurry = false;
    const input = el('input', { class: 'vs-input', id: 'vsSearch', type: 'search', autocomplete: 'off', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'vsList',
      'aria-label': 'Where do you want to go?', placeholder: 'Type a screen, a bill number or an address' });
    const list = el('div', { class: 'vs-list', id: 'vsList', role: 'listbox', 'aria-label': 'Choices' });
    const info = el('p', { class: 'vs-p vs-info', role: 'status' });
    const dlg = windowOf('vs-palette', 'Go anywhere', el('div', { class: 'vs-pad' }, el('label', { class: 'vs-label', for: 'vsSearch', text: 'Where do you want to go?' }), input, list, info));
    const mark = () => {
      Array.from(list.children).forEach((row, i) => {
        row.classList.toggle('on', i === at); row.setAttribute('aria-selected', String(i === at));
        if (i === at) { row.scrollIntoView({ block: 'nearest' }); input.setAttribute('aria-activedescendant', row.id); }
      });
      if (!shown.length) input.removeAttribute('aria-activedescendant');
    };
    const run = () => { const pick = shown[at]; if (pick) { dlg.close(); pick.run(); } };
    const show = (items) => {
      shown = items; at = Math.min(at, Math.max(0, items.length - 1));
      list.replaceChildren(...items.map((x, i) => el('div', { class: 'vs-row', id: 'vsRow' + i, role: 'option', onclick: () => { at = i; run(); } },
        el('span', { class: 'vs-t', text: x.title }), x.locked ? lock() : null, el('span', { class: 'vs-n', text: x.note }))));
      mark();
    };
    const fill = () => {
      const text = input.value.trim(), mine = ++asked;
      const byName = all.filter((x) => matches(text, x.title)), byNote = all.filter((x) => !byName.includes(x) && matches(text, x.title + ' ' + x.note));
      const screens = byName.concat(byNote).slice(0, 12);      // what is called that comes before what only mentions it
      at = 0; hurry = false; clearTimeout(timer); show(screens); info.textContent = '';
      if (text.length < 2) return;
      info.textContent = 'Looking for orders…';
      timer = setTimeout(async () => {
        let found = [], problem = '';
        try { found = (await get('/app/search?q=' + encodeURIComponent(text))).results; } catch { problem = 'Orders could not be searched just now.'; }
        if (mine !== asked || !dlg.open) return;       // something else was typed meanwhile
        show(screens.concat(found.map((x) => ({ title: x.title, note: x.note, run: () => open(x.url) }))));
        info.textContent = problem || (shown.length ? '' : 'Nothing found for “' + text + '”.');
        if (hurry) run();
      }, 180);
    };
    input.addEventListener('input', fill);
    dlg.addEventListener('close', () => { asked++; clearTimeout(timer); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (shown.length) { at = (at + (e.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length; mark(); }
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (shown.length) run(); else hurry = true;      // typed faster than the answer came: open the first one when it does
      }
    });
    fill();
    input.focus();
  }

  // ---------------------------------------------------------------- all keys
  function help() {
    closeOurs();
    const keys = [['Ctrl K', 'Go to any screen or order'], canOrder() && ['F8', 'New order, from any screen'], canOrder() && st.portal && ['F7', 'In a new order: copy the last one, without its number'],
      ...st.menu.map((m) => ['Alt ' + m.slot, m.title]),
      ...(st.portal ? [['Enter', 'In a form: the next box (boxes already filled are skipped)'], ['Shift Enter', 'In a form: back one box'], ['F2', 'Save the form'],
        ['↑ ↓', 'Move in a list; Enter opens the line'], ['← →', 'Next or previous tab, when a tab is selected']] : []),
      ['Esc', 'Close a window'], ['F1', 'This list']].filter(Boolean);
    const close = el('button', { type: 'button', class: 'vs-btn vs-primary', text: 'Close', onclick: () => dlg.close() });
    const dlg = windowOf('vs-small', 'Keys', el('div', { class: 'vs-pad' }, el('h2', { class: 'vs-h', text: 'Keys' }),
      el('div', { class: 'vs-keys' }, keys.map(([k, what]) => el('div', { class: 'vs-keyrow' }, el('kbd', { class: 'vs-kbd', text: k }), el('span', { text: what })))),
      el('div', { class: 'vs-acts' }, close)));
    close.focus();
  }

  // ---------------------------------------------------------------- forms: Enter goes to the next box, F2 saves
  // A form takes part with class "kf"; its save button carries data-save (it may sit outside the form, in the same window).
  const saveOf = (root) => Array.from(root.querySelectorAll('[data-save]')).find((b) => visible(b) && !b.disabled);
  const firstEmpty = (form) => { const boxes = Array.from(form.querySelectorAll('input,select,textarea')).filter((x) => visible(x) && !x.disabled); return boxes.find(emptyBox) || boxes[0]; };
  const emptyBox = (x) => x.type !== 'checkbox' && x.type !== 'radio' && !x.value.trim();
  function step(box, back) {
    const form = box.closest('form.kf');
    const boxes = Array.from(form.querySelectorAll('input,select,textarea')).filter((x) => visible(x) && !x.disabled && x.type !== 'file');
    const i = boxes.indexOf(box);
    const next = back ? boxes[i - 1] : boxes.slice(i + 1).find(emptyBox) || saveOf(box.closest('dialog') || form);
    if (!next) return;
    next.focus();
    if (next.select && next.type !== 'checkbox') next.select();
  }
  // ---------------------------------------------------------------- lists: arrows move between the lines, Enter opens
  const LINES = '#panel tbody tr[tabindex], dialog[open] tbody tr[tabindex]';
  function arrow(e) {
    const from = e.target.closest ? e.target.closest('tr[tabindex]') : null;
    const scope = topDialog() || document;
    const rows = Array.from(from ? from.parentNode.querySelectorAll('tr[tabindex]') : scope.querySelectorAll(LINES)).filter(visible);
    if (!rows.length) return false;
    const i = rows.indexOf(from);
    if (from) { const to = rows[i + (e.key === 'ArrowDown' ? 1 : -1)]; if (to) to.focus(); return true; }
    if (e.key === 'ArrowDown' && (e.target === document.body || e.target.type === 'search')) { rows[0].focus(); return true; }
    return false;
  }

  // ---------------------------------------------------------------- every shortcut, in one place
  function onKey(e) {
    if (!(st.ready || st.loading) || !token() || e.isComposing) return;
    const now = (go) => { if (st.ready) go(); else st.early = go; };      // pressed before the menu is there: done as soon as it is
    const k = e.key, take = () => { e.preventDefault(); e.stopPropagation(); };
    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl && !e.altKey && !e.shiftKey && k.toLowerCase() === 'k') { take(); return now(palette); }
    if (e.altKey && !ctrl && !e.shiftKey && /^(Digit|Numpad)\d$/.test(e.code)) { take(); const digit = Number(e.code.slice(-1)); return now(() => openSlot(digit)); }
    if (ctrl || e.altKey) return;
    if (k === 'F1') { take(); return now(help); }
    if (k === 'F8') { take(); return now(newOrder); }
    if (!st.portal || !st.ready) return;
    const dlg = topDialog();
    if (k === 'F2') { take(); const save = saveOf(dlg || document); if (save) save.click(); return; }
    if (e.target.vtPick && e.target.vtPick.key(e)) return take();      // a box with a list (portal-entry.js) has the first say
    if (k === 'Enter' && (/^(INPUT|SELECT)$/.test(e.target.tagName) || e.target.dataset?.enterNext !== undefined) && e.target.closest('form.kf')) { take(); return step(e.target, e.shiftKey); }
    if ((k === 'ArrowDown' || k === 'ArrowUp') && !e.shiftKey && arrow(e)) take();
    // Opening a line is the line's own click. Taken here so the same press cannot also press a button in the window it opens.
    if (k === 'Enter' && e.target.matches && e.target.matches('tr[tabindex]')) { take(); e.target.click(); }
  }
  document.addEventListener('keydown', onKey, true);

  // ---------------------------------------------------------------- start
  const CURRENT = { '/sales/': 'o2d', '/payments/': 'payments', '/delegation/': 'delegation', '/purchase/': 'purchase', '/decor/': 'decor',
    '/decor/quotation.html': 'decor', '/attendance/dashboard.html': 'attendance_owner' };
  async function startOldPage() {
    if (window.VT_PUBLIC_PAGE || !token()) return;
    openPart();
    window.addEventListener('hashchange', openPart);
    try { await load(); } catch { return; }      // no menu, or a password to change first: the page deals with the sign-in itself
    const home = document.querySelector('#backToPortalBtn, [aria-label="Back to the portal home"], .vt-portal-link');
    const button = el('button', { type: 'button', class: 'vs-open', id: 'vsMenuBtn', title: 'Menu (Ctrl K to go anywhere)', 'aria-label': 'Menu',
      onclick: () => drawer(CURRENT[location.pathname]) }, '☰', el('span', { class: 'vs-word', text: ' Menu' }));
    if (home && !home.classList.contains('vt-portal-link')) {      // side by side with the page's own way home
      const pair = el('span', { class: 'vs-pair' });
      home.before(pair);
      pair.append(button, home);
    }
    else { button.classList.add('vs-float'); document.body.append(button); }
  }
  // The portal calls start(); any other page that includes this file starts by itself.
  const start = (portal) => { st.portal = portal; };
  document.addEventListener('DOMContentLoaded', () => { if (!window.VT_PORTAL) startOldPage(); });

  return { revamp, progress, lock, start, load, side, drawer, palette, help, newOrder, open, toast, step, icon, moduleOf, canOrder, link,
    setLinks: (links) => { st.links = links; }, menu: () => st.menu, stop: () => { st.ready = false; st.menu = []; st.links = []; } };
})();
