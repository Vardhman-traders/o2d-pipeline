'use strict';
/* Keyboard entry for the forms people fill all day: a box that finds a choice from a few letters, and the order form itself.
 * Enter goes to the next empty box, Shift+Enter back, F2 saves (ui/shell.js). One order form for a new order, an edit and a missing bill number. */

// ------------------------------------------------------------------ a box with a list
// Every word typed must start a word of the choice. free: any text may be entered and the list only suggests (the down arrow picks one).
function pickBox({ id, options = [], free = false, placeholder = '', onPick = null, label }) {
  let list = options, shown = [], at = -1, first = '';
  const input = h('input', { type: 'text', id, autocomplete: 'off', role: 'combobox', 'aria-expanded': 'false', 'aria-controls': id + '_list', 'aria-autocomplete': 'list', placeholder });
  const pop = h('div', { class: 'pick-list', id: id + '_list', role: 'listbox', 'aria-label': label, hidden: true });
  const same = (a, b) => a.trim().toLowerCase() === b.trim().toLowerCase();
  const exact = () => list.find((o) => same(o, input.value)) || '';
  const mark = () => {
    [...pop.children].forEach((row, i) => {
      row.classList.toggle('on', i === at); row.setAttribute('aria-selected', String(i === at));
      if (i === at) { row.scrollIntoView({ block: 'nearest' }); input.setAttribute('aria-activedescendant', row.id); }
    });
    if (at < 0) input.removeAttribute('aria-activedescendant');
  };
  const close = () => { pop.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); };
  const open = () => {
    const typed = input.value.trim(), known = exact();
    if (free && !typed) return close();
    const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
    const fits = (o) => { const parts = o.toLowerCase().split(/[\s,/()-]+/); return words.every((w) => parts.some((p) => p.startsWith(w))); };
    shown = (known && !free) || !typed ? list : list.filter((o) => fits(o) && !(free && same(o, typed)));
    const rank = (o) => (typed && !known && o.toLowerCase().startsWith(typed.toLowerCase()) ? 0 : 1);      // what starts like that comes first
    if (!free) shown = [...shown].sort((a, b) => rank(a) - rank(b));
    shown = shown.slice(0, free ? 6 : 40);
    at = free ? -1 : Math.max(0, shown.indexOf(known || (typed ? '' : first)));
    if (!shown.length) return close();
    pop.replaceChildren(...shown.map((o, i) => h('div', { id: `${id}_o${i}`, role: 'option', text: o, onmousedown: (e) => { e.preventDefault(); choose(i); VTShell.step(input); } })));
    pop.hidden = false; input.setAttribute('aria-expanded', 'true');
    mark();
  };
  const choose = (i) => { input.value = shown[i]; close(); changed(); };
  let told = '';
  const changed = () => { const now = free ? input.value : exact(); if (now !== told) { told = now; if (onPick) onPick(now); } };
  input.addEventListener('input', () => { open(); changed(); });
  input.addEventListener('focus', () => { if (!free && !exact()) open(); });      // a filled box keeps its list shut until asked
  input.addEventListener('click', () => { if (!free && pop.hidden) open(); });
  input.addEventListener('blur', () => { const known = exact(); if (known && !free) input.value = known; close(); changed(); });
  // Asked by ui/shell.js before its own keys. true = dealt with here.
  input.vtPick = { key(e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (pop.hidden) { open(); return !pop.hidden; }
      at = e.key === 'ArrowDown' ? (at + 1) % shown.length : at <= 0 ? shown.length - 1 : at - 1;
      mark(); return true;
    }
    if (e.key === 'Escape' && !pop.hidden) { close(); return true; }
    if (e.shiftKey) return false;
    if (e.key === 'Tab' && !pop.hidden && at >= 0 && input.value.trim()) choose(at);
    if (e.key === 'Enter') {
      if (!pop.hidden && at >= 0) choose(at);
      else if (!free && input.value.trim() && !exact()) return true;      // no such choice: stay here
    }
    return false;
  } };
  return { input, node: h('div', { class: 'pick' }, input, pop), close, value: () => (free ? input.value.trim() : exact()),
    set: (v) => { input.value = v || ''; told = free ? input.value : exact(); },
    setOptions: (o) => { list = o; if (document.activeElement === input && !free) open(); }, startAt: (v) => { first = v || ''; } };
}

// ------------------------------------------------------------------ the order form
// kind: 'new', 'edit' (order = the order as the Shop screen lists it) or 'missing' (preset = { dcNo, orderRcvdDate, typeOfSubmission, billSeries }).
// lists: /o2d/order-form. The server checks everything again; what is checked here only saves a round trip.
function orderForm({ kind, id, lists, order = null, preset = null, bar = false, onSaved }) {
  const edit = kind === 'edit', say = h('p', { class: 'entry-msg', role: 'alert' });
  const date = h('input', { type: 'date', id: id + '_date', required: true });
  const via = pickBox({ id: id + '_via', label: 'Order received through', options: lists.orderVia, placeholder: 'Type a letter' });
  const type = pickBox({ id: id + '_type', label: 'Type of submission', options: lists.typeOfSubmission, placeholder: 'Type a few letters', onPick: () => typeChanged() });
  const bill = pickBox({ id: id + '_bill', label: 'Challan or invoice', options: ['Challan', 'Invoice'], onPick: () => askNumber() });
  const no = h('input', { type: 'text', id: id + '_no', autocomplete: 'off', inputmode: 'numeric', maxlength: 50 });
  const address = pickBox({ id: id + '_address', label: 'Address', options: lists.addresses, free: true, placeholder: 'For example Rohini' });
  const remarks = h('textarea', { id: id + '_remarks', rows: 1, 'data-enter-next': true, placeholder: 'Full address, phone number, rates' });
  const advance = h('input', { type: 'number', id: id + '_advance', min: 0, step: '0.01', inputmode: 'decimal' });
  const paid = pickBox({ id: id + '_paid', label: 'Advance paid by', options: lists.advanceMode, placeholder: 'Type a letter' });
  const numberNote = h('div', { class: 'entry-note', id: id + '_noNote', role: 'status' }), advanceNote = h('div', { class: 'entry-note' });
  no.setAttribute('aria-describedby', numberNote.id);
  // The label line also carries the box's own note, so a hint never pushes the page down.
  const box = (cls, label, input, node, need, note) => h('div', { class: 'field ' + cls }, h('div', { class: 'entry-label' }, h('label', { for: input.id }, label, need ? h('span', { class: 'need-star', 'aria-hidden': 'true', text: ' *' }) : null), note), node || input);
  const billBox = box('w2', 'Challan or invoice', bill.input, bill.node, true), paidBox = box('w2', 'Paid by', paid.input, paid.node, true), dateBox = box('w3', 'Order date', date, null, true);
  const save = h('button', { type: 'submit', class: 'btn primary', 'data-save': true, id: id + '_save' }, edit ? 'Save changes' : 'Save order', h('kbd', { text: 'F2' }));
  const clear = kind === 'new' ? h('button', { type: 'button', class: 'btn', id: id + '_clear', text: 'Clear', onclick: () => { reset(); focus(); } }) : null;
  const acts = h('div', { class: 'entry-acts' }, clear, save);
  // bar: on the Shop screen the title and the date sit in a bar of their own, as the date is hardly ever changed.
  const form = h('form', { class: 'kf entry' + (bar ? ' with-bar' : ''), id, novalidate: true, autocomplete: 'off', 'data-new-order': kind === 'new' },
    bar ? h('div', { class: 'entry-bar' }, h('h2', {}, h('button', { type: 'button', class: 'entry-fold', id: id + '_fold', 'aria-expanded': 'true' }, 'New order', VTShell.icon('down', 18))), dateBox) : null,
    h('div', { class: 'entry-grid' }, bar ? null : dateBox, box('w3', 'Received through', via.input, via.node, true), box(bar ? 'w4' : 'w3', 'Type of submission', type.input, type.node, true), billBox,
      box('w3 grow', 'DC / invoice no.', no, null, true, numberNote), h('i', { class: 'entry-break', 'aria-hidden': 'true' }), box('w4 grow', 'Address', address.input, address.node), box('w4 grow', 'Remarks', remarks), box('w2', 'Advance ₹', advance), paidBox),
    advanceNote, h('div', { class: 'entry-foot' }, say, acts));

  const either = () => lists.eitherTypes.includes(type.value());
  const billOf = () => (either() ? bill.value().toLowerCase() : '');
  const tell = (text, good) => { say.textContent = text; say.classList.toggle('good', !!good); };
  const note = (text, cls = '') => { numberNote.textContent = text; numberNote.className = 'entry-note ' + cls; };
  let asked = 0, next = null;
  function typeChanged() {
    billBox.hidden = !either();
    if (!either()) bill.set('');
    askNumber();
  }
  const query = (extra) => new URLSearchParams({ type_name: type.value(), date: date.value, ...(billOf() ? { bill: billOf() } : {}), ...extra });
  // Under the number: what comes next in its series while the box is empty, and whether what was typed is right once it is filled.
  async function askNumber() {
    const mine = ++asked, typed = no.value.trim();
    next = null; note('');
    if (edit || !type.value() || !date.value || (either() && !billOf())) return;
    let d;
    try { d = await api(typed ? '/o2d/doc-check?' + query({ number: typed }) : '/o2d/next-number?' + query()); } catch { return; }      // only a help: saving checks it again
    if (mine !== asked || !d.series || no.value.trim() !== typed) return;
    const name = d.series.toLowerCase();
    if (!typed) {
      next = d.next;
      if (next) note(`${d.last ? 'Last: ' + d.last : 'None yet'}. ↓ fills ${next}`);
    } else if (d.notDigits) note(`A ${name} number has digits only.`, 'bad');
    else if (d.duplicate) note(`${d.series} ${typed} is already used${/Challan$/.test(d.series) ? ' on this date' : ' this financial year'}.`, 'bad');
    else if (d.skipped.length) note(`Last is ${d.last}. Not entered yet: ${d.skipped.length > 6 ? d.skipped.slice(0, 6).join(', ') + ' and more' : d.skipped.join(', ')}.`, 'warn');
  }
  no.addEventListener('change', askNumber);
  no.addEventListener('input', () => { if (!no.value.trim()) askNumber(); else if (numberNote.textContent) { asked++; note(''); } });
  no.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown' && next && !no.value.trim()) { e.preventDefault(); no.value = next; askNumber(); } });
  date.addEventListener('change', askNumber);
  remarks.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.ctrlKey) { e.preventDefault(); remarks.setRangeText('\n', remarks.selectionStart, remarks.selectionEnd, 'end'); grow(); } });
  const grow = () => { remarks.style.height = 'auto'; remarks.style.height = Math.min(160, remarks.scrollHeight + 2) + 'px'; };
  remarks.addEventListener('input', grow);
  // Without an amount there is nothing to say how it was paid, so Enter passes that box by.
  const moneyBoxes = () => {
    paid.input.disabled = advance.disabled || !advance.value.trim();
    paidBox.hidden = !advance.value.trim();
    if (!advance.value.trim()) paid.set('');
    if (!edit) advanceNote.textContent = advance.value.trim() ? 'Goes straight to the cashier, who can correct it.' : '';
  };
  advance.addEventListener('input', moneyBoxes);

  const values = () => ({ orderRcvdDate: date.value, orderVia: via.value(), typeOfSubmission: type.value(), billSeries: billOf(), dcNo: no.value.trim(), shippingLocation: address.value(),
    detailedRemarks: remarks.value.trim(), ...(kind === 'missing' ? {} : { advanceAmount: advance.value.trim(), advanceMode: paid.input.disabled && !advance.disabled ? '' : paid.value() }), ...(edit ? { advanceEdit: !advance.disabled } : {}) });
  function wrong(v) {
    const pick = (b) => (b.input.value.trim() ? 'from the list' : '');
    for (const [ok, what, el, how] of [[v.orderRcvdDate, 'the order date', date], [v.orderVia, 'how the order was received', via.input, pick(via)], [v.typeOfSubmission, 'the type of submission', type.input, pick(type)],
      [!either() || v.billSeries, 'challan or invoice', bill.input], [v.dcNo, 'the DC / invoice number', no], [edit && advance.disabled || !v.advanceAmount || v.advanceMode, 'how the advance was paid', paid.input, pick(paid)]]) {
      if (!ok) { tell(how ? `Choose ${what} ${how}.` : `Fill in ${what}.`); el.focus(); return true; }
    }
    return false;
  }
  let busy = false;
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (busy) return;
    const v = values();
    if (wrong(v)) return;
    busy = true; save.disabled = true; tell('Saving…', true);
    const back = document.activeElement;
    try {
      const r = edit ? await api(`/o2d/orders/${order.slNo}/shop`, { method: 'PUT', body: v }) : await api(kind === 'missing' ? '/o2d/missing-entry' : '/o2d/orders', { method: 'POST', body: v });
      if (!r.success) throw new Error(r.message);
      tell('');
      if (kind === 'new') reset();
      onSaved(r, v);
    } catch (ex) { tell(ex.message); if (form.isConnected && back === document.body) no.focus(); }
    busy = false; save.disabled = false;
  });
  function reset() {
    tell('');
    fill({ orderRcvdDate: todayIST() });
  }
  function fill(o) {
    date.value = o.orderRcvdDate || todayIST();
    via.set(o.orderVia); type.set(o.typeOfSubmission);
    billBox.hidden = !either();
    bill.set({ challan: 'Challan', invoice: 'Invoice' }[o.billSeries]);
    no.value = o.dcNo || ''; address.set(o.shippingLocation); remarks.value = o.detailedRemarks || '';
    advance.value = o.amountReceivedRaw || '';
    if (edit) {
      if (o.paymentStatus && !lists.advanceMode.includes(o.paymentStatus)) paid.setOptions([...lists.advanceMode, o.paymentStatus]);
      advance.disabled = !o.advanceEditable;
      advanceNote.textContent = o.advanceEditable ? 'Can be changed until the cashier confirms it. Empty the amount to remove it.'
        : o.amountLocked ? 'The cashier has confirmed this advance, so it is locked.' : 'This amount was entered at receiving, so it cannot be changed here.';
    }
    moneyBoxes();
    if (edit) paid.set(o.paymentStatus);
    grow(); askNumber();
  }
  const focus = () => { const boxes = [via.input, type.input, ...(either() ? [bill.input] : []), no]; (boxes.find((x) => !x.value.trim()) || boxes[0]).focus(); };
  if (kind === 'missing') advance.closest('.field').hidden = true;
  fill(order || { orderRcvdDate: todayIST(), ...preset });
  const start = JSON.stringify(values());
  return { form, save, focus, reset, say: tell, changed: () => JSON.stringify(values()) !== start, startAt: (v) => { via.startAt(v.orderVia); type.startAt(v.typeOfSubmission); },
    repeat: (v) => { fill({ ...v, orderRcvdDate: todayIST(), dcNo: '', amountReceivedRaw: '' }); focus(); } };
}

// The same form in a window: an edit, a missing bill number, or a new order on a screen that has no order form of its own.
function orderWindow(title, options) {
  const f = orderForm({ ...options, onSaved: (r, v) => { done = true; dlg.close(); options.onSaved(r, v); } });
  let done = false;
  const cancel = h('button', { type: 'button', class: 'btn', text: 'Cancel', onclick: () => leave() });
  f.save.before(cancel);
  const dlg = dialog(title, [f.form], [], 'entry-box');
  const leave = async () => { if (done || !f.changed() || await confirmDialog('Leave without saving?', 'What you changed here is not saved yet.', 'Leave')) dlg.close(); };
  dlg.addEventListener('cancel', (e) => { e.preventDefault(); leave(); });
  f.focus();
  return dlg;
}
