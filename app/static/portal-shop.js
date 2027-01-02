'use strict';
/* O2D Portal > Shop: the new order on top, then the open orders, the one waiting longest first. The order form itself is portal-entry.js.
 * Any order, closed ones too, is found with the search box; while a search is on, the new order folds to its bar to make room.
 * Data: /o2d/shop (the list, with what each order waits for), /o2d/order-form (what the form offers), /o2d/search (every order),
 * /o2d/doc-gaps (missing bill numbers). */

// What is still to be done where the order is now (the server says which screen that is and what is missing).
const TODO = { start: 'Not started by the godown', prepare: 'Being prepared', deliver: 'Delivery not entered yet', receive: 'Delivered; receiving or payment not entered' };
const waitDays = (n) => (n === 0 ? 'Today' : n === 1 ? '1 day' : fmtInt(n) + ' days');

const ENTRY_SHUT = 'vt_entry_shut';      // this browser remembers that the new order was folded away
const entryShut = () => { try { return localStorage.getItem(ENTRY_SHUT) === '1'; } catch { return false; } };

async function renderShop(panel) {
  panel.replaceChildren(h('p', { class: 'note', text: 'Loading…' }));
  const mayEdit = hasFull('o2d_shop') || canManageOrders();
  let lists, orders, screens;
  try { [lists, { recentOrders: orders, screens }] = await Promise.all([api('/o2d/order-form'), api('/o2d/shop')]); }
  catch (ex) { return panel.replaceChildren(h('div', { class: 'msg error', text: ex.message })); }
  if (!panel.isConnected) return;
  const st = { view: 'all', page: 1, size: 25, found: null, seq: 0, fresh: null, shut: entryShut() };
  const open = (view = 'all') => orders.filter((o) => o.nowAt && (view === 'all' || o.nowAt === view));
  const cards = [{ view: 'all', name: 'All open', does: 'Every order not closed yet: the other four boxes added up.' }, ...screens];
  const whereNow = (o) => (o.nowAt ? h('span', { class: 'pill at-' + o.nowAt, text: screens.find((x) => x.view === o.nowAt).name }) : stagePill(o.stage || 'Closed'));
  const results = h('section', { class: 'order-results shop-list', 'aria-label': 'Orders' });
  const reload = async () => {
    try { orders = (await api('/o2d/shop')).recentOrders; } catch { return; }      // what is on the screen stays
    if (panel.isConnected && !st.found) draw();
  };

  // ---------------------------------------------------------------- the new order
  let form = null;
  const lastOrder = () => S.lastOrder || (orders[0] && { ...orders[0] });
  if (mayEdit) {
    form = orderForm({ kind: 'new', id: 'so', lists, bar: true, onSaved: (r, v) => {
      S.lastOrder = v; form.startAt(v);
      st.fresh = r.slNo; st.view = 'all'; st.page = 1;
      form.say(`Saved: ${v.dcNo}, Sl ${r.slNo}. Ready for the next order.`, true);
      form.focus();
      if (v.shippingLocation && !lists.addresses.some((a) => a.toLowerCase() === v.shippingLocation.toLowerCase())) lists.addresses.unshift(v.shippingLocation);
      clearSearch(); reload(); drawMissing();
    } });
    if (S.lastOrder) form.startAt(S.lastOrder);
    const repeat = () => { const last = lastOrder(); if (last) form.repeat(last); else VTShell.toast('There is no earlier order to copy.'); };
    form.form.addEventListener('keydown', (e) => { if (e.key === 'F7') { e.preventDefault(); repeat(); } });
    form.form.querySelector('.entry-msg').after(h('div', { class: 'entry-keys' }, h('span', {}, h('kbd', { text: 'Enter' }), ' next box'), h('span', {}, h('kbd', { text: 'Shift Enter' }), ' back'),
      h('button', { type: 'button', class: 'linklike', id: 'so_repeat', onclick: repeat }, h('kbd', { text: 'F7' }), ' copy the last order')));
  }

  // ---------------------------------------------------------------- the orders
  // The server decides what may be changed; this only keeps a button away that would be refused.
  const closed = (o) => (o.stage ? o.stage === 'Closed' : !o.nowAt);
  const mayChange = (o) => (closed(o) ? canManageOrders() : mayEdit);
  const afterEdit = (slNo, said) => { VTShell.toast(said); st.fresh = slNo; reload(); drawMissing(); if (st.found) search(); };
  const edit = (o) => (closed(o) ? openOrderEditBySl(o.slNo, (n) => afterEdit(o.slNo, n.title + '.'))
    : orderWindow(`Edit ${o.dcNo || 'order'} (Sl ${o.slNo})`, { kind: 'edit', id: 'se', lists, order: o, onSaved: () => afterEdit(o.slNo, `Order ${o.dcNo || o.slNo} is saved.`) }));
  const two = (top, under) => [h('span', { class: 'top' }, top), under ? h('span', { class: 'under', text: under }) : null];
  const waited = (o) => h('span', { class: 'wait' + (o.waitingDays > 3 ? ' long' : o.waitingDays > 1 ? ' some' : ''), text: waitDays(o.waitingDays) });
  const row = (o, older) => h('tr', { class: 'clickable-row' + (o.slNo === st.fresh ? ' fresh' : ''), tabindex: '0', title: 'Open the order', 'data-sl': o.slNo, onclick: () => details(o) },
    older ? null : h('td', { class: 'c-wait' }, two(waited(o), o.slNo === st.fresh ? 'just saved' : o.todo === 'receive' ? 'since delivery' : 'since the order')),
    h('td', { class: 'c-bill' }, two(h('strong', { text: o.dcNo || '–' }), [o.typeOfSubmission, o.photoCount ? `${o.photoCount} photo${o.photoCount === 1 ? '' : 's'}` : ''].filter(Boolean).join(', '))),
    h('td', { class: 'c-where' }, two(o.shippingLocation || 'No address', o.detailedRemarks)),
    h('td', { class: 'c-now' }, two(whereNow(o), TODO[o.todo] || (o.deliveredByWhom ? 'Delivered by ' + o.deliveredByWhom : ''))),
    h('td', { class: 'c-date' }, two(fmtDate(o.orderRcvdDate), o.orderVia)),
    h('td', { class: 'c-act' }, mayChange(o) ? h('button', { type: 'button', class: 'btn small', text: 'Edit', 'aria-label': `Edit ${o.dcNo || 'Sl ' + o.slNo}`, onclick: (e) => { e.stopPropagation(); edit(o); }, onkeydown: (e) => e.stopPropagation() })
      : mayEdit ? h('span', { class: 'under', title: 'Only someone who manages orders can change a closed order', text: 'Closed' }) : null));
  const table = (rows, older) => h('div', { class: 'table-wrap' }, h('table', { id: 'shopTable' }, h('thead', {}, h('tr', {}, [older ? null : 'Waiting', 'Bill no.', 'Address and remarks', 'Where it is now', 'Order date'].filter(Boolean).map((t) => h('th', { text: t })), h('th', {}, h('span', { class: 'sr-only', text: 'Edit' })))),
    h('tbody', {}, rows.map((o) => row(o, older)))));
  const tile = ({ view, name, does }) => {
    const list = open(view), most = Math.max(0, ...list.map((o) => o.waitingDays));
    return h('div', { class: 'shop-tile t-' + view + (view === st.view ? ' on' : '') }, h('button', { type: 'button', class: 'tile-main', 'data-view': view, 'aria-pressed': String(view === st.view), onclick: () => { st.view = view; st.page = 1; draw(); results.querySelector(`[data-view="${view}"]`).focus(); } },
      h('span', { class: 'tile-name', text: name }), h('span', { class: 'tile-n' }, h('b', { text: fmtInt(list.length) }), h('span', { text: !list.length ? 'nothing waiting' : most ? `longest ${waitDays(most)}` : 'all from today' }))),
      h('button', { type: 'button', class: 'tile-eye', 'aria-label': 'What is ' + name + '?', 'aria-describedby': 'does_' + view }, VTShell.icon('eye', 18)), h('span', { class: 'tile-does', id: 'does_' + view, role: 'tooltip', text: does }));
  };
  // The new order is folded to its bar by hand, or while a search is on. F8 always opens it, and what was typed stays.
  function drawFold() {
    if (!form) return;
    const folded = st.shut || !!st.found;
    form.form.parentElement?.classList.toggle('folded', folded);
    form.form.querySelector('.entry-fold').setAttribute('aria-expanded', String(!folded));
  }
  function setShut(shut) {
    st.shut = shut;
    try { localStorage.setItem(ENTRY_SHUT, shut ? '1' : ''); } catch { /* not remembered */ }
    drawFold();
  }
  function draw() {
    const wasOn = results.contains(document.activeElement) ? document.activeElement.closest('tr')?.dataset.sl : null;
    drawFold();
    if (st.found) {
      const n = st.found.length, what = [find.value.trim() && `“${find.value.trim()}”`, day.value && fmtDate(day.value)].filter(Boolean).join(', ');
      results.replaceChildren(h('div', { class: 'list-head' }, h('h2', { class: 'shop-h', id: 'shopCount', role: 'status', text: n ? `Found ${fmtInt(n)}${n >= 100 ? ' or more' : ''} order${n === 1 ? '' : 's'} for ${what}` : `No order found for ${what}` }),
        h('button', { type: 'button', class: 'btn', id: 'shopBack', text: 'Back to open orders', onclick: () => { clearSearch(); draw(); find.focus(); } })),
      n ? table(st.found, true) : h('p', { class: 'list-none', text: 'Try part of the bill number or the address.' }));
    } else {
      // The one just saved comes first, so it is seen to have arrived; then the longest wait.
      const shown = open(st.view).sort((a, b) => (b.slNo === st.fresh) - (a.slNo === st.fresh) || b.waitingDays - a.waitingDays || a.slNo - b.slNo), pages = Math.max(1, Math.ceil(shown.length / st.size));
      st.page = Math.min(st.page, pages);
      const from = (st.page - 1) * st.size, go = (n) => { st.page = n; draw(); results.scrollIntoView({ block: 'nearest' }); };
      results.replaceChildren(h('div', { class: 'list-head' }, h('h2', { class: 'shop-h', text: 'Needs attention' }), h('span', { class: 'note', text: 'Open orders only, the longest wait first' })),
        h('div', { class: 'tiles', role: 'group', 'aria-label': 'Show' }, cards.map(tile)),
        shown.length ? table(shown.slice(from, from + st.size)) : h('p', { class: 'list-none', text: open().length ? `Nothing is waiting at ${cards.find((x) => x.view === st.view).name}.` : 'No order is open. A new one shows here as soon as it is saved.' }),
        pages > 1 ? h('div', { class: 'pager' }, h('span', { text: `Showing ${from + 1}–${Math.min(from + st.size, shown.length)} of ${fmtInt(shown.length)} orders` }), h('nav', { 'aria-label': 'Pages' },
          h('button', { type: 'button', class: 'btn small', text: '‹ Previous', disabled: st.page === 1, onclick: () => go(st.page - 1) }), h('span', { text: `Page ${st.page} of ${pages}` }),
          h('button', { type: 'button', class: 'btn small', text: 'Next ›', disabled: st.page === pages, onclick: () => go(st.page + 1) }))) : '');
    }
    if (wasOn) results.querySelector(`tr[data-sl="${wasOn}"]`)?.focus({ preventScroll: true });
  }
  function details(o) {
    const facts = [['Order date', fmtDate(o.orderRcvdDate)], ['Received through', o.orderVia], ['Type', o.typeOfSubmission], ['Address', o.shippingLocation], ['Remarks', o.detailedRemarks], ['Entered by', o.createdBy], ['Ready by', o.readyByWhom],
      ['Colour making by', o.colourMakingBy], ['Where it is now', [o.nowAt ? screens.find((x) => x.view === o.nowAt).name : o.stage || 'Closed', TODO[o.todo]].filter(Boolean).join(': ')], ['Status picked by the godown', o.deliveryStatus || 'None yet'], ['Delivered by', [o.deliveredByWhom, o.deliveredByDetail].filter(Boolean).join(' - ')], ['Delivered at', o.materialDeliveryDateTime ? fmtDate(o.materialDeliveryDateTime.slice(0, 10)) + ', ' + o.materialDeliveryDateTime.slice(11, 16) : ''],
      ['Cartage', o.cartage === '' || o.cartage == null ? '' : fmtMoney(o.cartage)], ['Received on', o.dateOfReceiving ? fmtDate(o.dateOfReceiving) : ''], ['Payment', o.paymentStatus], ['Amount', o.amountReceived === '' || o.amountReceived == null ? '' : fmtMoney(o.amountReceived)]].filter(([, v]) => v);
    const photos = h('div'), close = h('button', { type: 'button', class: 'btn', text: 'Close', onclick: () => dlg.close() });
    const change = mayChange(o) ? h('button', { type: 'button', class: 'btn primary', text: 'Edit', onclick: () => { dlg.close(); edit(o); } }) : null;
    const dlg = dialog(`${o.dcNo || 'Order'} (Sl ${o.slNo})`, [h('dl', { class: 'facts' }, facts.map(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })])), photos], [close, change].filter(Boolean));
    (change || close).focus();
    if (o.photoCount) showOrderPhotos(o.slNo, photos, false);
  }

  // ---------------------------------------------------------------- finding an order, also an older or closed one
  const find = h('input', { type: 'search', id: 'shopFind', placeholder: 'Find any order: bill number or address', 'aria-label': 'Find any order by bill number or address, closed orders too', autocomplete: 'off', value: S.find || '' });
  const day = h('input', { type: 'date', id: 'shopDay', title: 'Orders of one day, closed ones too', 'aria-label': 'Orders of one day' });
  const clearSearch = () => { st.seq++; find.value = ''; day.value = ''; st.found = null; };
  let timer = null;
  async function search() {
    clearTimeout(timer);
    const mine = ++st.seq, text = find.value.trim();
    if (!text && !day.value) { st.found = null; return draw(); }
    const q = new URLSearchParams(); if (text) q.set('dc_no', text); if (day.value) q.set('date', day.value);
    try {
      const d = await api('/o2d/search?' + q);
      if (mine === st.seq) { st.found = d.results; draw(); }
    } catch (ex) { if (mine === st.seq) results.replaceChildren(h('div', { class: 'msg error', text: ex.message })); }
  }
  find.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  find.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });
  day.addEventListener('change', search);

  // ---------------------------------------------------------------- missing bill numbers
  const missing = h('button', { type: 'button', class: 'btn', id: 'missingBtn', onclick: () => missingNumbers(lists, () => { reload(); drawMissing(); }) });
  async function drawMissing() {
    try { const { total } = await api('/o2d/doc-gaps'); missing.replaceChildren('Missing numbers', h('b', { class: 'count-dot' + (total ? '' : ' none'), text: total > 999 ? '999+' : fmtInt(total) })); } catch { missing.replaceChildren('Missing numbers'); }
  }
  missing.append('Missing numbers');
  form?.form.querySelector('.entry-bar').append(h('button', { type: 'button', class: 'btn', id: 'so_back', onclick: () => VTShell.newOrder() }, 'Open', h('kbd', { text: 'F8' })));
  form?.form.querySelector('.entry-fold').addEventListener('click', (e) => { if (e.currentTarget.getAttribute('aria-expanded') === 'true') setShut(true); else VTShell.newOrder(); });
  form?.form.addEventListener('neworder', () => { if (st.found) { clearSearch(); draw(); } setShut(false); });
  S.toolsSlot.classList.add('wide-find');
  S.toolsSlot.replaceChildren(find, day);
  S.actionsSlot.replaceChildren(missing);
  panel.replaceChildren(...(form ? [h('section', { class: 'entry-card', 'aria-label': 'New order' }, form.form)] : []), results);
  draw(); drawMissing();
  if (S.find) search(); else if (form && !st.shut && !document.querySelector('dialog[open]') && !matchMedia('(pointer: coarse)').matches) form.focus();      // on a touch screen that would open the keyboard over the page
  S.find = '';
  S.timer = setInterval(() => { if (!document.hidden && !document.querySelector('dialog[open]')) reload(); }, 60000);
}

// Bill numbers nobody has entered. A number opens the order form with that number in it; a number that needs no bill is closed with a reason.
async function missingNumbers(lists, onChange) {
  const body = h('div', { id: 'missingBody' }, h('p', { class: 'note', text: 'Loading…' }));
  const close = h('button', { type: 'button', class: 'btn', text: 'Close', onclick: () => dlg.close() });
  const dlg = dialog('Missing bill numbers', [body], [close], 'wide');
  const load = async () => {
    let d;
    try { d = await api('/o2d/doc-gaps'); } catch (ex) { return body.replaceChildren(h('div', { class: 'msg error', text: ex.message })); }
    const enter = (series, key, n) => {
      const type = (d.seriesTypes[series] || [])[0] || '';
      orderWindow(`Enter ${series.toLowerCase()} ${n}`, { kind: 'missing', id: 'sm', lists, preset: { dcNo: String(n), orderRcvdDate: /Challan$/.test(series) ? key : todayIST(), typeOfSubmission: type, billSeries: lists.eitherTypes.includes(type) ? (/Challan$/.test(series) ? 'challan' : 'invoice') : '' },
        onSaved: () => { VTShell.toast(`${series} ${n} is entered.`); load(); onChange(); } });
    };
    const noBill = (series, key, r) => formDialog({ title: r.count > 1 ? `No bill for ${series.toLowerCase()} ${r.from} to ${r.to}` : `No bill for ${series.toLowerCase()} ${r.from}`, submitLabel: 'Close the number' + (r.count > 1 ? 's' : ''),
      fields: [{ name: 'reason', label: 'Why is there no bill?', hint: 'For example: voided in BUSY', required: true, maxlength: 300 }],
      onSubmit: async (v) => { await api('/o2d/doc-gaps/void', { method: 'POST', body: { doc_type: series, series_key: key, number_from: r.from, number_to: r.to, reason: v.reason } }); load(); onChange(); } });
    const MOST = 30;
    const block = (title, series, key, g) => h('section', { class: 'gap' }, h('h3', {}, title, h('span', { class: 'note', text: ` ${fmtInt(g.total)} missing, highest entered is ${g.highest}` })),
      g.ranges.map((r) => h('div', { class: 'gap-row' }, h('div', { class: 'gap-nums' }, Array.from({ length: Math.min(r.count, MOST) }, (_, i) => r.from + i).map((n) => (d.canPunch ? h('button', { type: 'button', class: 'btn small', 'data-gap': n, title: 'Enter this bill', text: n, onclick: () => enter(series, key, n) }) : h('span', { class: 'gap-n', text: n }))),
        r.count > MOST ? h('span', { class: 'note', text: `and ${r.from + MOST} to ${r.to}` }) : null), d.canResolve ? h('button', { type: 'button', class: 'linklike', text: r.count > 1 ? 'No bill for any of these' : 'No bill', onclick: () => noBill(series, key, r) }) : null)),
      g.truncated ? h('p', { class: 'note', text: 'Only the latest 200 are listed. A very large gap is usually one mistyped number.' }) : null);
    const part = (heading, kids) => (kids.length ? [h('h2', { class: 'gap-h', text: heading }), kids] : []);
    const daily = (series, list) => list.map((g) => block(fmtDate(g.date), series, g.date, g)), yearly = (series, list) => list.map((g) => block('Year ' + g.fy, series, g.fy, g));
    body.replaceChildren(...(d.total ? [part('Challan', daily('Challan', d.challan)), d.olderChallanDays ? h('p', { class: 'note', text: `${d.olderChallanDays} older days come up once these are done.` }) : null, part('Invoice', yearly('Invoice', d.invoice)),
      part('Sales return challan', daily('Sales Return Challan', d.salesReturnChallan)), part('Sales return invoice', yearly('Sales Return Invoice', d.salesReturnInvoice))].flat(3).filter(Boolean) : [h('p', { class: 'note', text: 'No bill number is missing.' })]));
    (body.querySelector('button') || close).focus();
  };
  load();
}
