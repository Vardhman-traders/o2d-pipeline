'use strict';
/* O2D Portal > Shop: the new order on top, the orders still running below it. The order form itself is portal-entry.js.
 * Data: /o2d/shop (the list), /o2d/order-form (what the form offers), /o2d/search (older orders), /o2d/doc-gaps (missing bill numbers). */

const godownStatus = (o) => h('span', { class: 'pill ' + (!o.deliveryStatus ? 's-godown' : /^cancel/i.test(o.deliveryStatusRaw) ? 's-cancelled' : /deliver/i.test(o.deliveryStatusRaw) ? 's-closed' : 's-dispatch'),
  text: o.deliveryStatus || 'Awaiting godown' });
const SHOP_VIEWS = [['all', 'All', () => true], ['godown', 'With the godown', (o) => !o.deliveryStatus], ['moving', 'Being prepared or sent', (o) => o.deliveryStatus && !/^deliver/i.test(o.deliveryStatusRaw)],
  ['delivered', 'Delivered', (o) => /^deliver/i.test(o.deliveryStatusRaw)]];

async function renderShop(panel) {
  panel.replaceChildren(h('p', { class: 'note', text: 'Loading…' }));
  const mayEdit = hasFull('o2d_shop') || canManageOrders();
  let lists, orders;
  try { [lists, { recentOrders: orders }] = await Promise.all([api('/o2d/order-form'), api('/o2d/shop')]); }
  catch (ex) { return panel.replaceChildren(h('div', { class: 'msg error', text: ex.message })); }
  if (!panel.isConnected) return;
  const st = { view: 'all', page: 1, size: 25, found: null, seq: 0, fresh: null };
  const results = h('div', { class: 'order-results' });
  const reload = async () => {
    try { orders = (await api('/o2d/shop')).recentOrders; } catch { return; }      // what is on the screen stays
    if (panel.isConnected && !st.found) draw();
  };

  // ---------------------------------------------------------------- the new order
  let form = null;
  const lastOrder = () => S.lastOrder || (orders[0] && { ...orders[0] });
  if (mayEdit) {
    form = orderForm({ kind: 'new', id: 'so', lists, onSaved: (r, v) => {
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
    form.form.querySelector('.entry-foot').append(h('div', { class: 'entry-keys' }, h('span', {}, h('kbd', { text: 'Enter' }), ' next box'), h('span', {}, h('kbd', { text: 'Shift Enter' }), ' back'),
      h('button', { type: 'button', class: 'linklike', id: 'so_repeat', onclick: repeat }, h('kbd', { text: 'F7' }), ' copy the last order')));
  }

  // ---------------------------------------------------------------- the orders
  const row = (o, older) => {
    const mine = orders.find((x) => x.slNo === o.slNo);
    return h('tr', { class: 'clickable-row' + (o.slNo === st.fresh ? ' fresh' : ''), tabindex: '0', title: 'Open the order', 'data-sl': o.slNo, onclick: () => details(o, mine) },
      h('td', { text: fmtDate(o.orderRcvdDate) }), h('td', {}, h('strong', { text: o.dcNo || '–' }), o.photoCount ? h('span', { class: 'photo-n', title: 'Photos of this order', text: `${o.photoCount} photo${o.photoCount === 1 ? '' : 's'}` }) : null),
      h('td', { text: o.typeOfSubmission }), h('td', { text: o.shippingLocation }), h('td', {}, older ? stagePill(o.stage) : godownStatus(o)), h('td', { text: o.deliveredByWhom }),
      h('td', {}, mine && mayEdit ? h('button', { type: 'button', class: 'btn small', text: 'Edit', onclick: (e) => { e.stopPropagation(); edit(mine); }, onkeydown: (e) => e.stopPropagation() }) : null));
  };
  const table = (rows, older) => h('div', { class: 'table-wrap' }, h('table', { id: 'shopTable' }, h('thead', {}, h('tr', {}, ['Date', 'Bill no.', 'Type', 'Address', older ? 'Stage' : 'Godown status', 'Delivered by', ''].map((t) => h('th', { text: t })))),
    h('tbody', {}, rows.map((o) => row(o, older)))));
  function draw() {
    const wasOn = results.contains(document.activeElement) ? document.activeElement.closest('tr')?.dataset.sl : null;
    if (st.found) {
      results.replaceChildren(h('h2', { class: 'shop-h', id: 'shopCount', role: 'status', text: st.found.length ? `Found ${fmtInt(st.found.length)}${st.found.length >= 100 ? ' or more' : ''} order${st.found.length === 1 ? '' : 's'}` : 'No order found' }), st.found.length ? table(st.found, true) : '');
    } else {
      const shown = orders.filter(SHOP_VIEWS.find(([k]) => k === st.view)[2]), pages = Math.max(1, Math.ceil(shown.length / st.size));
      st.page = Math.min(st.page, pages);
      const from = (st.page - 1) * st.size, go = (n) => { st.page = n; draw(); results.scrollIntoView({ block: 'nearest' }); };
      results.replaceChildren(h('div', { class: 'shop-head' }, h('h2', { class: 'shop-h', text: 'Orders still running' }),
        h('div', { class: 'shop-views', role: 'group', 'aria-label': 'Show' }, SHOP_VIEWS.map(([k, label, fits]) => h('button', { type: 'button', 'data-view': k, 'aria-pressed': String(k === st.view), onclick: () => { st.view = k; st.page = 1; draw(); results.querySelector(`[data-view="${k}"]`).focus(); } },
          label, h('b', { text: fmtInt(orders.filter(fits).length) }))))),
      shown.length ? table(shown.slice(from, from + st.size)) : h('div', { class: 'card empty', text: orders.length ? 'No orders here.' : 'No orders are running. A new one shows here as soon as it is saved.' }),
      pages > 1 ? h('div', { class: 'pager' }, h('span', { text: `Showing ${from + 1}–${Math.min(from + st.size, shown.length)} of ${fmtInt(shown.length)} orders` }), h('nav', { 'aria-label': 'Pages' },
        h('button', { type: 'button', class: 'btn small', text: '‹ Previous', disabled: st.page === 1, onclick: () => go(st.page - 1) }), h('span', { text: `Page ${st.page} of ${pages}` }),
        h('button', { type: 'button', class: 'btn small', text: 'Next ›', disabled: st.page === pages, onclick: () => go(st.page + 1) }))) : '');
    }
    if (wasOn) results.querySelector(`tr[data-sl="${wasOn}"]`)?.focus({ preventScroll: true });
  }
  const edit = (o) => orderWindow(`Edit ${o.dcNo || 'order'} (Sl ${o.slNo})`, { kind: 'edit', id: 'se', lists, order: o, onSaved: () => { VTShell.toast(`Order ${o.dcNo || o.slNo} is saved.`); st.fresh = o.slNo; clearSearch(); reload(); drawMissing(); } });
  function details(o, mine) {
    const facts = [['Order date', fmtDate(o.orderRcvdDate)], ['Received through', o.orderVia], ['Type', o.typeOfSubmission], ['Address', o.shippingLocation], ['Remarks', o.detailedRemarks], ['Entered by', o.createdBy], ['Ready by', o.readyByWhom],
      ['Colour making by', o.colourMakingBy], ['Delivery status', o.deliveryStatus || 'Awaiting godown'], ['Delivered by', [o.deliveredByWhom, o.deliveredByDetail].filter(Boolean).join(' - ')], ['Delivered at', o.materialDeliveryDateTime ? fmtDate(o.materialDeliveryDateTime.slice(0, 10)) + ', ' + o.materialDeliveryDateTime.slice(11, 16) : ''],
      ['Cartage', o.cartage === '' || o.cartage == null ? '' : fmtMoney(o.cartage)], ['Received on', o.dateOfReceiving ? fmtDate(o.dateOfReceiving) : ''], ['Payment', o.paymentStatus], ['Amount', o.amountReceived === '' || o.amountReceived == null ? '' : fmtMoney(o.amountReceived)]].filter(([, v]) => v);
    const photos = h('div'), close = h('button', { type: 'button', class: 'btn', text: 'Close', onclick: () => dlg.close() });
    const change = mine && mayEdit ? h('button', { type: 'button', class: 'btn primary', text: 'Edit', onclick: () => { dlg.close(); edit(mine); } }) : null;
    const dlg = dialog(`${o.dcNo || 'Order'} (Sl ${o.slNo})`, [h('dl', { class: 'facts' }, facts.map(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })])), photos], [close, change].filter(Boolean));
    (change || close).focus();
    if (o.photoCount) showOrderPhotos(o.slNo, photos, false);
  }

  // ---------------------------------------------------------------- finding an order, also an older or closed one
  const find = h('input', { type: 'search', id: 'shopFind', placeholder: 'Find a bill number or address', 'aria-label': 'Find a bill number or address, closed orders too', autocomplete: 'off', value: S.find || '' });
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
    try { const { total } = await api('/o2d/doc-gaps'); missing.replaceChildren('Missing numbers', h('b', { class: 'count-dot' + (total ? '' : ' none'), text: fmtInt(total) })); } catch { missing.replaceChildren('Missing numbers'); }
  }
  missing.append('Missing numbers');
  S.toolsSlot.replaceChildren(find, day);
  S.actionsSlot.replaceChildren(missing);
  panel.replaceChildren(...(form ? [h('section', { class: 'card entry-card', 'aria-label': 'New order' }, h('h2', { class: 'shop-h', text: 'New order' }), form.form)] : []), results);
  draw(); drawMissing();
  if (S.find) search(); else if (form && !document.querySelector('dialog[open]') && !matchMedia('(pointer: coarse)').matches) form.focus();      // on a touch screen that would open the keyboard over the page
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
