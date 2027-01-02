'use strict';
/* Dashboard > Overview: one report, told from the orders to the money. Every figure and sentence comes from /admin/dashboard
   (app/dashboard.py); nothing is added up here. Loaded after portal.js and uses its helpers (h, s, api, showTip, orderTools ...). */

const signed = (n) => (n < 0 ? '−' : '') + fmtMoney(Math.abs(n));
const inMenu = (url) => VTShell.menu().some((m) => m.url === url || m.screens.some((x) => x.url === url));      // may this person open it?

// "was 5 h on 1 Jan", the same figure for the period before and which dates that was: only when the server found that period complete enough to compare with.
function wasOn(range) {
  const then = (range.previous_from === range.previous_to ? 'on ' : 'in ') + spanOf({ from: range.previous_from, to: range.previous_to });
  return (now, before, fmt, moreIsGood) => {
    if (now == null || before == null) return null;
    const same = fmt(now) === fmt(before);
    return h('span', { class: 'chg' + (same ? '' : now > before === moreIsGood ? ' good' : ' bad'), text: same ? `same ${then}` : `${now > before ? '▲' : '▼'} was ${fmt(before)} ${then}` });
  };
}

const shortMoney = (n) => { const a = Math.abs(n); return (n < 0 ? '−' : '') + '₹' + (a >= 1e7 ? nDec.format(a / 1e7) + ' Cr' : a >= 1e5 ? nDec.format(a / 1e5) + ' L' : a >= 1e3 ? nDec.format(a / 1e3) + 'k' : nInt.format(a)); };

/* Lines (or pairs of columns) over time, on one scale. One Tab stop: left and right move from step to step, Enter opens that step's orders. */
function timeChart(rows, series, { label, onPick, columns = false, fmt = fmtInt, axis = (v) => nInt.format(v) }) {
  const wrap = h('div', { class: 'lines' + (onPick ? ' opens' : ''), tabindex: '0', role: 'img', 'aria-label': label + '. Left and right arrows read it step by step; the table button lists every value.' });
  let at = -1, width = 0, move = () => {};
  const draw = (W) => {
    const H = 220, m = { l: columns ? 52 : 34, r: 12, t: 12, b: 24 }, pw = W - m.l - m.r, ph = H - m.t - m.b, slot = pw / rows.length;
    const max = Math.max(...rows.flatMap((r) => series.map((x) => r[x.key])), 1), step = Math.max(1, niceStep(max)), top = step * Math.ceil(max / step);
    const x = (i) => m.l + slot * (i + 0.5), y = (v) => m.t + ph - (Math.max(v, 0) / top) * ph;
    const svg = s('svg', { class: 'col-chart', width: W, height: H, viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true' });
    for (let v = 0; v <= top; v += step) {
      svg.append(s('line', { class: v ? 'grid-line' : 'base-line', x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }), s('text', { x: m.l - 7, y: y(v) + 4, 'text-anchor': 'end' }, axis(v)));
    }
    const every = Math.ceil(rows.length / Math.max(2, Math.floor(pw / 74)));
    rows.forEach((r, i) => { if (i % every === 0) svg.append(s('text', { x: x(i), y: H - 6, 'text-anchor': 'middle' }, fmtDate(r.from))); });
    const band = s('rect', { class: 'band', x: 0, y: m.t, width: slot, height: ph, visibility: 'hidden' });
    svg.append(band);
    let dots = [];
    if (columns) {
      const w = Math.max(2, Math.min(14, (slot * 0.76 - 2) / series.length));
      rows.forEach((r, i) => series.forEach((q, k) => {
        const v = r[q.key];
        if (v > 0) svg.append(s('rect', { class: 'fill ' + q.cls, x: x(i) + (k - series.length / 2) * (w + 2) + 1, y: y(v), width: w, height: Math.max(1, m.t + ph - y(v)), rx: Math.min(3, w / 2) }));
      }));
    } else {
      series.forEach((q) => {
        const d = rows.map((r, i) => `${i ? 'L' : 'M'}${x(i)},${y(r[q.key])}`).join(' ');
        if (q.area) svg.append(s('path', { class: 'area ' + q.cls, d: `${d} L${x(rows.length - 1)},${y(0)} L${x(0)},${y(0)} Z` }));
        svg.append(s('path', { class: 'line ' + q.cls, d }));
      });
      dots = series.map((q) => s('circle', { class: 'pt ' + q.cls, r: 4.5, visibility: 'hidden' }));
      svg.append(...dots);
    }
    move = (i, e) => {
      at = i;
      for (const mark of [band, ...dots]) mark.setAttribute('visibility', i >= 0 ? 'visible' : 'hidden');
      if (i < 0) return hideTip();
      band.setAttribute('x', x(i) - slot / 2);
      dots.forEach((d, k) => { d.setAttribute('cx', x(i)); d.setAttribute('cy', y(rows[i][series[k].key])); });
      const box = wrap.getBoundingClientRect();
      showTip(e || { clientX: box.left + x(i), clientY: box.top + 40 }, spanOf(rows[i]), series.map((q) => [fmt(rows[i][q.key]), q.label]));
    };
    svg.addEventListener('pointermove', (e) => move(Math.max(0, Math.min(rows.length - 1, Math.floor((e.clientX - wrap.getBoundingClientRect().left - m.l) / slot))), e));
    svg.addEventListener('pointerleave', () => move(-1));
    if (onPick) svg.addEventListener('click', () => { if (at >= 0) onPick(rows[at]); });
    wrap.replaceChildren(svg);
  };
  wrap.addEventListener('keydown', (e) => {
    const to = { ArrowLeft: Math.max(0, at - 1), ArrowRight: Math.min(rows.length - 1, at + 1), Home: 0, End: rows.length - 1 }[e.key];
    if (to !== undefined) { e.preventDefault(); move(to); } else if (e.key === 'Enter' && at >= 0 && onPick) { e.preventDefault(); onPick(rows[at]); }      // or the same key press would also close the list
  });
  wrap.addEventListener('blur', () => move(-1));
  new ResizeObserver(() => { const w = Math.round(wrap.clientWidth); if (w > 40 && w !== width) { width = w; draw(w); } }).observe(wrap);
  return wrap;
}
const spanOf = (r) => (r.from === r.to ? fmtDate(r.from) : `${fmtDate(r.from)} – ${fmtDate(r.to)}`);
const legend = (items) => h('div', { class: 'keys' }, items.map(([cls, text]) => h('span', {}, h('i', { class: cls }), text)));
const tipOn = (el, head, lines) => {
  const show = (e) => showTip(e, head, lines);
  el.addEventListener('pointermove', show); el.addEventListener('focus', show); el.addEventListener('pointerleave', hideTip); el.addEventListener('blur', hideTip);
  return el;
};

/* A chart with its heading, its colour key and a table of the same figures one click away. */
function figure(id, title, keys, chart, cols, rows) {
  const plot = h('div', { class: 'plot' }), btn = h('button', { type: 'button', class: 'linklike', id: id + 'Table' });
  const draw = () => {
    hideTip();
    btn.textContent = S.tableView[id] ? 'Show the chart' : 'Show as a table';
    plot.replaceChildren(S.tableView[id] ? tableFor(cols, rows) : chart());
  };
  btn.addEventListener('click', () => { S.tableView[id] = !S.tableView[id]; draw(); });
  draw();
  return h('figure', { class: 'fig-box', id }, h('figcaption', {}, h('h3', { text: title }), btn), keys ? legend(keys) : null, plot);
}

/* Shares of a whole as a ring; the list beside it says the same in words and numbers, and opens the orders. */
function ring(parts, total, onPick) {
  const R = 62, svg = s('svg', { class: 'ring', width: 160, height: 160, viewBox: '-80 -80 160 160', 'aria-hidden': 'true' }), round = 2 * Math.PI * R;
  let done = 0;
  for (const p of parts) {
    const len = (p.orders / total) * round;
    const arc = s('circle', { class: p.cls, r: R, 'stroke-dasharray': `${Math.max(0, len - 2)} ${round - Math.max(0, len - 2)}`, 'stroke-dashoffset': -done, transform: 'rotate(-90)' });
    svg.append(tipOn(arc, p.name, [[fmtInt(p.orders), 'orders'], [fmtPct(p.orders / total), 'of all']]));
    done += len;
  }
  svg.append(s('text', { class: 'ring-n', y: 4, 'text-anchor': 'middle' }, fmtInt(total)), s('text', { y: 24, 'text-anchor': 'middle' }, 'orders'));
  return h('div', { class: 'ring-row' }, svg, h('ul', {}, parts.map((p) => h('li', {}, h('button', { type: 'button', class: 'rowlink', onclick: () => onPick(p) },
    h('i', { class: 'key ' + p.cls }), h('span', { text: p.name }), h('b', { class: 'end', text: fmtPct(p.orders / total) }))))));
}

/* One bar per row: name, bar, value. */
function bars(rows, { fmt = fmtInt, onPick, tip }) {
  const big = Math.max(...rows.map((r) => Math.abs(r.value)), 1);
  return h('div', { class: 'hbars' }, rows.map((r) => {
    const row = h(onPick && r.pick !== false ? 'button' : 'div', onPick && r.pick !== false ? { type: 'button', class: 'hbar', onclick: () => onPick(r) } : { class: 'hbar' },
      h('span', { class: 'hbar-name', text: r.name }), h('span', { class: 'hbar-track' }, h('i', { class: r.cls || 'c-in', style: `width:${(Math.abs(r.value) / big) * 100}%` })), h('b', { text: r.text || fmt(r.value) }));
    return tip ? tipOn(row, r.name, tip(r)) : row;
  }));
}
const rate = (part) => (part == null ? '' : part >= 0.85 ? 'r-good' : part >= 0.7 ? 'r-mid' : 'r-bad');      // how good a share is, as a colour

function overviewReport(d, filters, options) {
  const hd = d.headline, pv = d.previous || {}, w = d.waiting, m = d.money, buy = d.purchase;
  const filtered = Object.keys(filters).length > 0;
  const period = { date_from: d.range.from, date_to: d.range.to }, was = wasOn(d.range);
  const open = (title, params) => openDrilldown(title, { ...filters, include_archived: true, ...params });
  const count = (n, title, params, cls) => h('button', { type: 'button', class: 'linklike ' + (cls || ''), text: n, onclick: () => open(title, params) });
  // One finding with its charts, and how it follows from the one before.
  const part = (id, title, link, ...kids) => ({ title, node: h('div', { class: 'part', id }, h('h3', { class: 'part-title', text: title }), link ? h('p', { class: 'link-line', text: link }) : null, kids) });
  // A heading that says the finding and opens its charts on a click. What is open stays open when the period or the figures change.
  const chapter = (key, topic, ...found) => {
    const parts = found.filter(Boolean);
    if (!parts.length) return null;
    const body = h('div', { class: 'chapter-body', id: 'ov_' + key }, parts.map((x) => x.node));
    const btn = h('button', { type: 'button', class: 'chapter-btn', 'data-chapter': key, 'aria-controls': body.id }, h('span', { class: 'topic', text: topic }), h('span', { class: 'finding', text: parts[0].title }), VTShell.icon('down', 20));
    const draw = () => { body.hidden = !S.ovOpen[key]; btn.setAttribute('aria-expanded', String(!body.hidden)); };
    btn.addEventListener('click', () => { S.ovOpen[key] = !S.ovOpen[key]; hideTip(); draw(); drawAll(); });
    draw();
    return Object.assign(h('section', { class: 'chapter' }, h('h2', {}, btn), body), { redraw: draw, key });
  };
  const go = d.words.links;
  const live = ['Awaiting godown', 'Awaiting dispatch', 'Awaiting receiving', 'Closed'];
  const fact = (value, label, chg, cls) => h('div', { class: 'fact' }, h('b', { class: cls || '', text: value }), h('span', { text: label }), chg);

  // ---- 1. the headline, and how far the orders of this period have got
  const packed = hd.orders - hd.awaiting_godown, gone = packed - hd.awaiting_dispatch;
  const step = (cls, label, n, stages, left, leftText, leftStage) => {
    const more = left ? count(`${fmtInt(left)} ${leftText}`, leftStage === 'Cancelled' ? 'Cancelled orders' : `${label}: ${leftText}`, { ...period, stage: [leftStage] }, 'st-more') : null;
    return h('li', { class: cls },
    h('span', { class: 'st-label', text: label }),
    h('span', { class: 'st-line' }, count(fmtInt(n), label, { ...period, stage: stages }, 'st-n'), cls === 'j-placed' ? null : h('span', { class: 'chg', text: hd.orders ? fmtPct(n / hd.orders) : '' }), cls === 'j-placed' ? more : null),
    h('span', { class: 'st-bar', 'aria-hidden': 'true' }, h('i', { style: `width:${hd.orders ? (n / hd.orders) * 100 : 0}%` })),
    h('span', { class: 'st-left' }, cls === 'j-placed' ? was(hd.orders, pv.orders, fmtInt, true) : more));
  };
  const top = h('header', { class: 'ov-top' },
    h('h2', { class: 'ov-title', text: d.words.title }), h('p', { class: 'ov-lead', text: d.words.lead }), d.words.compared ? h('p', { class: 'ov-compared', text: d.words.compared }) : null,
    hd.orders || hd.cancelled ? h('ol', { class: 'journey', 'aria-label': 'How far the orders of this period have got' },
      step('j-placed', 'Orders placed', hd.orders, live, hd.cancelled, 'cancelled besides', 'Cancelled'),
      step('j-packed', 'Prepared by the godown', packed, live.slice(1), hd.awaiting_godown, 'still with the godown', 'Awaiting godown'),
      step('j-gone', 'Delivered', gone, live.slice(2), hd.awaiting_dispatch, 'not delivered yet', 'Awaiting dispatch'),
      step('j-closed', 'Received and payment noted', hd.closed, ['Closed'], hd.awaiting_receiving, 'without receiving details', 'Awaiting receiving')) : null);

  // ---- 2. are the deliveries keeping up, and where do the orders come from
  const each = d.flow.by === 'week' ? 'Week' : 'Day';
  const series = [{ key: 'placed', label: 'placed', cls: 'c-in', area: true }, { key: 'delivered', label: 'delivered', cls: 'c-out' }];
  const pace = d.flow.points.length > 1 && (d.flow.placed || d.flow.delivered) ? part('ovPace', d.words.pace, d.range.days === 1 ? null : go.pace,
    figure('pace', `Orders by ${each.toLowerCase()}`, [['c-in', 'Placed'], ['c-out', 'Delivered']],
      () => timeChart(d.flow.points, series, { label: `Orders placed and delivered, by ${each.toLowerCase()}`, onPick: (r) => open('Orders placed ' + spanOf(r), { date_from: r.from, date_to: r.to }) }),
      [{ head: each, get: spanOf }, { head: 'Placed', num: 1, get: (r) => fmtInt(r.placed) }, { head: 'Delivered', num: 1, get: (r) => fmtInt(r.delivered) }], d.flow.points)) : null;

  const named = (rows) => rows.map((r) => ({ ...r, name: r.name || 'Not written', value: r.orders, text: null, key: r.name || '__none__' }));
  const withRest = (g) => [...named(g.rows), ...(g.rest ? [{ name: 'All others', value: g.rest, orders: g.rest, pick: false, cls: 'c-rest' }] : [])];
  const groupCols = (head) => [{ head, get: (r) => r.name }, { head: 'Orders', num: 1, get: (r) => fmtInt(r.orders) }, { head: 'Usual time to deliver', num: 1, get: (r) => (r.median_hours == null ? '–' : fmtHours(r.median_hours)) }, { head: 'Within a day', num: 1, get: (r) => (r.within_24h == null ? '–' : fmtPct(r.within_24h)) }];
  const speedTip = (r) => [[fmtInt(r.orders), 'orders'], ...(r.median_hours == null ? [] : [[fmtHours(r.median_hours), 'usual time to deliver']])];
  const channelRows = withRest(d.channels).map((r) => ({ ...r, cls: 'k' + Math.max(0, (options.channel || []).indexOf(r.name)) % 5 }));      // a channel keeps its colour, whatever is filtered
  const areaRows = withRest(d.areas);
  const source = hd.orders ? part('ovSource', d.words.source || 'Where the orders came from', go.source, h('div', { class: 'split' },
    figure('channels', 'How they were ordered', null, () => ring(channelRows, d.channels.total, (p) => open('Ordered by ' + p.name, { ...period, channel: [p.key], stage: live })), groupCols('Order via'), channelRows),
    figure('areas', 'Where they were sent', null, () => bars(areaRows, { tip: speedTip, onPick: (r) => open('Orders for ' + r.name, { ...period, shipping_location: [r.key], stage: live }) }), groupCols('Location'), areaRows))) : null;

  // ---- 3. how fast, and by whom
  const carriers = named(d.carriers.rows);
  const speedRows = d.speeds.map((x, i) => ({ ...x, name: x.label, value: x.orders, cls: 'age' + i }));
  const speed = hd.median_hours == null ? null : part('ovSpeed', d.words.speed, go.speed, h('div', { class: 'facts across' },
    fact(fmtHours(hd.median_hours), 'usual time from order to delivery', was(hd.median_hours, pv.median_hours, fmtHours, false)),
    fact(fmtPct(hd.within_24h), 'delivered within a day', was(hd.within_24h, pv.within_24h, fmtPct, true)),
    fact(fmtHours(hd.p90_hours), '9 in 10 are delivered within this', was(hd.p90_hours, pv.p90_hours, fmtHours, false)),
    hd.cartage > 0 ? fact(fmtMoney(hd.cartage), 'cartage on these orders', was(hd.cartage, pv.cartage, fmtMoney, false)) : null),
  h('div', { class: 'split' },
    figure('speeds', 'Time from order to delivery', null, () => bars(speedRows, { onPick: (r) => open('Delivered: ' + r.name.toLowerCase(), { ...period, min_hours: r.min_hours, ...(r.under_hours == null ? {} : { under_hours: r.under_hours }) }) }),
      [{ head: 'Time', get: (r) => r.name }, { head: 'Orders', num: 1, get: (r) => fmtInt(r.orders) }], speedRows),
    h('div', { class: 'fig-box', id: 'carriers' }, h('h3', { text: 'Who delivered them' }), h('div', { class: 'table-wrap' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', { text: 'Delivered by' }), h('th', { class: 'num', text: 'Orders' }), h('th', { class: 'num', text: 'Usual time' }), h('th', { text: 'Within a day' }))),
      h('tbody', {}, carriers.map((r) => h('tr', {}, h('td', {}, count(r.name, 'Delivered by ' + r.name, { ...period, delivered_by: [r.key], stage: live.slice(2) })), h('td', { class: 'num', text: fmtInt(r.orders) }),
        h('td', { class: 'num', text: r.median_hours == null ? '–' : fmtHours(r.median_hours) }),
        h('td', {}, r.within_24h == null ? '–' : h('span', { class: 'meter ' + rate(r.within_24h) }, h('span', {}, h('i', { style: `width:${r.within_24h * 100}%` })), h('b', { text: fmtPct(r.within_24h) })))))))))));

  // ---- 4. what is waiting right now: where, and for how long
  const most = Math.max(...w.stages.map((x) => x.orders), 1);
  const stack = () => h('div', { class: 'stack' }, w.stages.filter((x) => x.orders).map((x) => h('div', { class: 'stack-row' },
    h('span', { class: 'stack-label', text: 'Waiting ' + x.where }),
    h('span', { class: 'stack-track' }, x.ages.map((n, i) => {
      if (!n) return null;
      const a = w.ages[i], says = a.label.toLowerCase();
      return tipOn(h('button', { type: 'button', class: 'age' + i, style: `width:${(n / most) * 100}%`, 'aria-label': `${fmtInt(n)} orders waiting ${x.where}, ${says}`,
        onclick: () => open(`Waiting ${x.where}, ${says}`, { stage: [x.stage], min_age: a.min_age, ...(a.max_age == null ? {} : { max_age: a.max_age }) }) }), 'Waiting ' + x.where, [[fmtInt(n), says]]);
    })), h('b', { text: fmtInt(x.orders) }))));
  const oldest = h('div', { class: 'fig-box oldest' }, h('h3', { text: 'Waiting the longest' }), h('ol', {}, w.oldest.map((o) => h('li', {}, h('button', { type: 'button', class: 'rowlink', onclick: () => openOrderDetail(o.sl_no) },
    h('b', { text: o.dc_inv_no || 'Sl ' + o.sl_no }), h('span', { class: 'grow', text: o.shipping_location || '' }), stagePill(o.stage), h('span', { class: 'end' + (o.days > 7 ? ' late' : ''), text: `${fmtInt(o.days)} day${o.days === 1 ? '' : 's'}` }))))));
  const seeAll = can('dashboard_orders') ? h('button', { type: 'button', class: 'linklike', id: 'ovAllOpen', text: 'See all of them in All orders', onclick: () => { S.ordersPreset = { period: 'any', filters }; VTShell.open('/#dashboard/orders'); } }) : null;
  const waits = part('ovWaiting', d.words.waiting, go.waiting, w.orders ? h('div', { class: 'split' },
    h('div', {}, figure('waiting', 'Open orders by days waiting', w.ages.map((a, i) => ['age' + i, a.label]), stack,
      [{ head: 'Waiting', get: (x) => x.where }, ...w.ages.map((a, i) => ({ head: a.label, num: 1, get: (x) => fmtInt(x.ages[i]) })), { head: 'All', num: 1, get: (x) => fmtInt(x.orders) }], w.stages),
    h('p', { class: 'note' }, 'Every open order, whatever its date. ', seeAll)), oldest) : null);

  // ---- 5. what it did to the money
  let cash = null;
  if (m) {
    const moved = [['From orders', m.orders, 'in'], ['From VT Decor', m.decor, 'in'], ['Sales typed in Payments', m.sales, 'in'], ['Other payments received', m.received, 'in'], ['Paid out', m.paid, 'out'], ['Spent on VT Decor', m.decor_paid, 'out']]
      .filter(([, v]) => v).map(([name, v, way]) => ({ name, value: v, cls: way === 'in' ? 'c-out' : 'c-paid', text: (way === 'out' ? '−' : '') + signed(v) }));
    const vendors = buy ? buy.vendors.map((v) => ({ ...v, name: v.vendor, value: v.amount, cls: 'c-buy' })) : [];
    const say = [filtered ? 'Money and purchases cover the whole business, not only the orders you filtered.' : null,
      m.older_moved_out ? 'Older payment entries of these dates were moved to the archive file and are not in these charts. The balances do include them.' : null].filter(Boolean);
    const both = [{ key: 'came', label: 'came in', cls: 'c-out' }, { key: 'went', label: 'went out', cls: 'c-paid' }];
    cash = part('ovMoney', d.words.money, go.money, h('div', { class: 'facts across' },
      fact(signed(m.now.cash), 'cash in hand now', null, m.now.cash < 0 ? 'below' : ''), fact(signed(m.now.bank), 'bank now, as on the Payments screen', null, m.now.bank < 0 ? 'below' : ''),
      buy && buy.entries ? buy.sites.map((x) => fact(fmtMoney(x.amount), `bought for the ${x.site.toLowerCase()}`, null)) : null),
    m.points.length > 1 && moved.length ? figure('cash', `Money by ${each.toLowerCase()}`, [['c-out', 'Came in'], ['c-paid', 'Went out']],
      () => timeChart(m.points, both, { label: `Money in and out, by ${each.toLowerCase()}`, columns: true, fmt: signed, axis: shortMoney }),
      [{ head: each, get: spanOf }, { head: 'Came in', num: 1, get: (r) => signed(r.came) }, { head: 'Went out', num: 1, get: (r) => signed(r.went) }], m.points) : null,
    moved.length || vendors.length ? h('div', { class: 'split' },
      moved.length ? figure('sources', 'Where it came from and went', null, () => bars(moved, {}), [{ head: 'What', get: (r) => r.name }, { head: 'Amount', num: 1, get: (r) => r.text }], moved) : null,
      vendors.length ? figure('vendors', 'Bought the most from', null, () => bars(vendors, { fmt: fmtMoney, tip: (r) => [[fmtMoney(r.amount), ''], [fmtInt(r.entries), 'purchases']] }),
        [{ head: 'Vendor', get: (r) => r.name }, { head: 'Purchases', num: 1, get: (r) => fmtInt(r.entries) }, { head: 'Value', num: 1, get: (r) => fmtMoney(r.amount) }], vendors) : null) : null,
    say.map((t) => h('p', { class: 'note', text: t })));
  }

  // ---- 6. the team's tasks
  const people = d.people || [], full = Math.max(...people.map((p) => p.on_time + p.late + p.open), 1);
  const KINDS = [['on_time', 'On time', 'age0'], ['late', 'Late', 'age2'], ['open', 'Still open', 'c-rest'], ['overdue', 'Overdue now', 'age3']];
  const parts = (p) => ({ ...p, open: p.open - p.overdue });
  const team = people.length ? part('ovTeam', d.words.team, go.team, figure('team', 'Tasks by person', KINDS.map(([, text, cls]) => [cls, text]),
    () => h('div', { class: 'hbars' }, people.map((p) => tipOn(h('div', { class: 'hbar' }, h('span', { class: 'hbar-name', text: p.name }),
      h('span', { class: 'hbar-track parts' }, KINDS.map(([k, , cls]) => (parts(p)[k] ? h('i', { class: cls, style: `width:${(parts(p)[k] / full) * 100}%` }) : null))), h('b', { text: fmtInt(p.on_time + p.late + p.open) })),
    p.name, KINDS.map(([k, text]) => [fmtInt(parts(p)[k]), text.toLowerCase()])))),
    [{ head: 'Person', get: (p) => p.name }, ...KINDS.map(([k, text]) => ({ head: text, num: 1, get: (p) => fmtInt(parts(p)[k]) }))], people)) : null;

  // ---- 7. what to settle, so that the figures above are complete
  const settle = d.to_settle.length ? part('ovSettle', 'To settle, so these figures are complete', go.settle, h('ul', { class: 'settle' }, d.to_settle.map((x) => {
    const words = [h('b', { class: 'due', text: fmtInt(x.count) }), h('span', {}, h('strong', { text: x.text }), h('span', { class: 'why', text: x.why }))];
    return h('li', {}, inMenu(x.url) ? VTShell.link(x.url, 'rowlink', {}, words, h('span', { class: 'end', text: 'Open' })) : h('div', { class: 'rowlink' }, words));
  }))) : null;
  const gaps = d.moved_out ? h('p', { class: 'note', text: `${fmtInt(d.moved_out)} finished orders of these dates were moved to the archive file and are not counted.` }) : null;
  const chapters = [chapter('orders', 'Orders', source), chapter('deliveries', 'Deliveries', speed, pace), chapter('waiting', 'Waiting now', waits), chapter('money', 'Money', cash), chapter('team', 'Team and open points', team, settle)].filter(Boolean);
  const all = h('button', { type: 'button', class: 'linklike', id: 'ovAll', onclick: () => { const on = !chapters.every((c) => S.ovOpen[c.key]); chapters.forEach((c) => { S.ovOpen[c.key] = on; c.redraw(); }); drawAll(); } });
  function drawAll() { all.textContent = chapters.every((c) => S.ovOpen[c.key]) ? 'Close all' : 'Open all'; }
  drawAll();
  return h('article', { class: 'report' }, top, gaps, h('div', { class: 'chapters-head' }, h('p', { class: 'note', text: 'Click a heading to see its charts and tables.' }), all), chapters);
}

async function renderDashboard(panel) {
  let options = {};
  try { options = await api('/admin/orders/filter-options'); } catch { /* the filters just have no choices */ }
  if (!panel.isConnected) return;
  const body = h('div', { id: 'dash-body' }, h('p', { class: 'note', text: 'Loading…' }));
  const stamp = h('span', { class: 'note', id: 'dashStamp' });
  const dl = h('button', { type: 'button', class: 'btn', text: 'Download Excel' });
  const tools = orderTools('dash', options, () => load());
  let seq = 0, shown = '';
  async function load() {
    if (!tools.ok()) return;
    const mine = ++seq, filters = tools.filters();      // a slow, older answer must never overwrite a newer one
    body.classList.add('loading');
    try {
      const d = await api('/admin/dashboard?' + queryFrom({ ...tools.range(), ...filters }));
      if (mine !== seq || !panel.isConnected) return;
      const same = JSON.stringify([d, filters]);
      if (same !== shown) { shown = same; hideTip(); body.replaceChildren(overviewReport(d, filters, options)); }      // nothing new: leave the page, and the cursor, alone
      stamp.textContent = 'Updated ' + new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false });
    } catch (ex) {
      if (mine === seq && ex.message !== 'Session ended') { shown = ''; body.replaceChildren(h('div', { class: 'msg error', text: ex.message })); }
    } finally { if (mine === seq) body.classList.remove('loading'); }
  }
  dl.addEventListener('click', async () => {
    if (!tools.ok()) return;
    dl.disabled = true;
    try { await downloadFile('/admin/export.xlsx?' + queryFrom({ ...tools.range(), ...tools.filters() }), 'orders.xlsx'); } catch (ex) { alert(ex.message); }
    dl.disabled = false;
  });
  panel.replaceChildren(tools.applied, body);
  S.toolsSlot.replaceChildren(...tools.nodes);
  S.actionsSlot.replaceChildren(stamp, dl);
  await load();
  if (!panel.isConnected) return;
  S.timer = setInterval(() => { if (!panel.isConnected) stopTimer(); else if (!document.hidden) load(); }, 30000);
}
