const token = sessionStorage.getItem('vt_token');
const why = (s) => s === 401 ? 'Not signed in on this page (401). Sign in to the main app in THIS tab, using the SAME address as this page (for example 127.0.0.1:8021, not localhost), then open this page again in the same tab.'
  : s === 403 ? 'Refused (403): the export password or the code was wrong, or that code was already used (wait for a new one), or there were too many tries.'
  : s === 409 ? 'Refused (409): an export is already running. Its progress is shown under "Right now" at the top of this page.' : 'Refused (' + s + ')';
const out = document.getElementById('out');
if (!token) out.textContent = 'You are not signed in. Sign in to the main app as an admin in THIS browser tab, then open this page again in the same tab.';
const body = () => JSON.stringify({
  password: document.getElementById('pw').value, totp: document.getElementById('otp').value,
  groups: [...document.querySelectorAll('.g:checked')].map(x => x.value),
  attachments: document.getElementById('files').checked,
  mode: document.getElementById('full').checked ? 'full' : 'auto'});
const call = (path, opt) => fetch('/admin/vault' + path, {...opt, headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}});
// Fetch one file, compare it with what the server says it should be, hand it to the browser's downloads, and only then tell the server
// to delete its copy. A download that breaks off is tried again.
const save = async (job, part, path, name, size, sha256) => {
  let problem = '';
  for (let attempt = 1; attempt <= 4; attempt++) {
    try {
      const d = await call('/export/' + job + path);
      if (d.status === 404) throw Object.assign(new Error('A file is no longer on the server: another tab took this export over, or the server restarted. If no other tab has it, make the export again.'), {final: true});
      if (!d.ok) throw new Error('the server answered ' + d.status);
      const blob = await d.blob();
      if (blob.size !== size) throw new Error('it arrived incomplete');
      if (window.crypto && crypto.subtle) {
        const got = [...new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer()))].map(b => b.toString(16).padStart(2, '0')).join('');
        if (got !== sha256) throw new Error('it arrived damaged');
      }
      const a = document.createElement('a'), url = URL.createObjectURL(blob);
      a.href = url; a.download = name; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 120000);   // give the memory back once the browser has written the file
      await wait(500);
      for (let i = 0; i < 3; i++) { try { if ((await call('/export/' + job + '/saved/' + part, {method: 'POST'})).status < 500) break; } catch { /* once more */ } await wait(2000); }
      return;
    } catch (e) {
      if (e.final) throw e;
      problem = e.message; await wait(3000 * attempt);
    }
  }
  throw new Error('The file ' + name + ' could not be downloaded (' + problem + '). Check the internet connection, then use "Collect its files in this tab".');
};
const clearSecrets = () => { document.getElementById('pw').value = ''; document.getElementById('otp').value = ''; };
document.getElementById('plan').onclick = async () => {
  out.textContent = 'Working...';
  const r = await call('/plan', {method: 'POST', body: body()}); clearSecrets();
  if (!r.ok) { out.textContent = why(r.status); return; }
  const j = await r.json();
  const waiting = Object.entries(j.records).map(([kind, why]) => kind + ': ' + (why.completed || 0) + ' completed' +
    Object.entries(why).filter(([w]) => w !== 'completed').map(([w, n]) => '\n    stays here: ' + n + ' - ' + w).join('')).join('\n');
  out.textContent = 'Only completed records are exported. The rest stays here and goes in a later export, once it is completed.\n\n' + waiting + '\n\nRows per table:\n' + Object.entries(j.tables).map(([t, n]) => t + ': ' + n).join('\n') + '\n\nNever exported: ' + j.never_exported.join(', ');
};
const bout = document.getElementById('bout');
document.getElementById('batches').onclick = async () => {
  const r = await call('/batches');
  if (!r.ok) { bout.textContent = why(r.status); return; }
  const rows = await r.json();
  const codes = (b) => !['pending', 'confirmed'].includes(b.status) || !b.summary ? '' : '\n    export file: ' + b.summary.sha256 + (b.summary.packs || []).map(p => '\n    files pack ' + p.n + ': ' + p.sha256).join('');
  bout.textContent = rows.length ? rows.map(b => 'batch ' + b.batch_no + '  ' + b.kind + (b.kind === 'delta' ? ' (on ' + b.base_batch + ')' : '') + '  ' + b.status + '  ' + b.created_at.slice(0, 19) + codes(b)).join('\n') : 'No batches yet.';
};
document.getElementById('confirm').onclick = async () => {
  const n = document.getElementById('bn').value.trim();
  if (!/^[0-9]+$/.test(n)) { bout.textContent = 'Type the batch number first.'; return; }
  const r = await call('/batches/' + n + '/confirm', {method: 'POST', body: body()}); clearSecrets();
  bout.textContent = r.ok ? 'Batch ' + n + ' confirmed. The next export will only carry what changes after it.' :
    r.status === 409 ? 'That batch cannot be confirmed (it is not waiting for confirmation).' : r.status === 404 ? 'No such batch.' : why(r.status);
};
// ------------------------------------------------------------------ what is running, in whichever tab it was started
const el = (id) => document.getElementById(id);
const wait = (ms) => new Promise(res => setTimeout(res, ms));
const STAGE = {starting: 'Starting', tables: 'Copying the tables', files: 'Locking photos and documents', locking: 'Locking the data', saving: 'Finishing', waiting: 'Paused until the finished files are downloaded'};
const ago = (s) => s < 60 ? s + ' seconds' : Math.floor(s / 60) + ' min ' + (s % 60) + ' s';
const left = (s) => {   // rounded, because it is an estimate
  if (s.stage !== 'files' && s.stage !== 'waiting') return '';
  if (s.seconds_left == null) return ' Working out the time left...';
  const m = Math.ceil(s.seconds_left / 60);
  return ' About ' + (m <= 1 ? 'a minute' : m < 60 ? m + ' minutes' : Math.floor(m / 60) + ' h ' + (m % 60) + ' min') + ' left.';
};
const amount = (s) => (STAGE[s.stage] || 'Working') + (s.progress && s.progress.total ? ': ' + s.progress.done + ' of ' + s.progress.total + ' (' + Math.floor(100 * s.progress.done / s.progress.total) + '%)' : '...');
let mine = null;   // the job this tab follows and will download
const showNow = (s) => {
  const run = s.state === 'running', bar = el('nowbar');
  bar.hidden = !run;
  if (run && s.progress && s.progress.total) bar.value = 100 * s.progress.done / s.progress.total; else bar.removeAttribute('value');
  el('stop').hidden = !run || s.stopping;
  el('collect').hidden = !!mine || !(run || (s.state === 'ready' && s.files_waiting));
  const batch = s.batch_no ? 'Batch ' + s.batch_no + ', started' : 'Started';
  el('nowtext').textContent = run ? (s.stopping ? 'Stopping... ' : '') + amount(s) + (s.stopping ? '' : '.' + left(s))
    : s.state === 'ready' ? 'An export is finished. ' + s.files_waiting + ' file(s) are waiting to be downloaded.'
    : s.state === 'failed' ? 'The last export failed (' + s.error + '). See the server log. You can start a new one.'
    : s.state === 'stopped' ? 'The last export was stopped. You can start a new one.' : 'No export is running.';
  el('nowmore').textContent = s.state === 'none' ? '' : batch + ' by ' + s.by + (run ? ', running for ' : ', took ') + ago(s.seconds) + '.'
    + (run && s.quiet_seconds > 300 ? ' Nothing has moved for ' + ago(s.quiet_seconds) + ': it may be stuck. You can stop it.' : '')
    + (mine ? ' This tab downloads the files while they are made; keep it open.' : run ? ' The tab that started it will download the files. If that tab was closed, collect them here.'
      : s.state === 'ready' ? ' If the tab that made it is closed, collect them here within 30 minutes.' : '');
};
const refresh = async () => {
  try {
    const r = await call('/current');
    if (r.ok) showNow(await r.json());
    else { el('nowtext').textContent = why(r.status); el('nowbar').hidden = el('stop').hidden = el('collect').hidden = true; return r.status !== 401; }
  } catch { el('nowtext').textContent = 'The server is not answering. Trying again...'; }
  return true;
};
(async () => {
  if (!token) { el('nowtext').textContent = 'Sign in first.'; return; }
  while (await refresh()) await wait(document.hidden ? 10000 : 3000);
})();

// Follow one export to the end and download its files. Any answer other than "still going" ends the wait with a clear message.
const follow = async (job) => {
  mine = job; refresh();
  const got = new Map();   // pack number -> line on screen, for the files this tab has saved
  const lines = () => [...got.values()].join('\n');
  try {
    for (let misses = 0; ;) {
      await wait(2000);
      let r;
      try { r = await call('/export/' + job); } catch { r = null; }
      if (!r || r.status >= 500) {
        if (++misses > 30) throw new Error('The server stopped answering. Open this page again and look under "Right now".');
        continue;
      }
      misses = 0;
      if (r.status === 404) throw new Error('This tab no longer has that export: it was taken over in another tab, or the server restarted and it has to be made again.');
      if (!r.ok) throw new Error(why(r.status));
      const s = await r.json();
      if (s.state === 'failed') throw new Error('Export failed (' + s.error + ').' + (got.size ? ' Delete the photo files it already saved: they cannot be used.' : ''));
      if (s.state === 'stopped') throw new Error('The export was stopped. Its files were removed from the server.' + (got.size ? ' Delete the photo files it already saved: they cannot be used.' : ''));
      for (const p of (s.packs || [])) {
        if (got.has(p.n) || !(s.waiting || []).includes('pack' + p.n)) continue;
        out.textContent = lines() + (got.size ? '\n' : '') + 'Downloading photo file ' + (p.n + 1) + '...';
        await save(job, 'pack' + p.n, '/pack/' + p.n, 'files-batch' + s.batch_no + '-' + (p.n + 1) + '.bin', p.size, p.sha256);
        got.set(p.n, 'Photo file ' + (p.n + 1) + ' saved: ' + p.size + ' bytes, sha256 ' + p.sha256);
      }
      if (s.state === 'ready') { await finish(job, s, lines(), got); return; }
      out.textContent = lines() + (got.size ? '\n' : '') + amount(s);
    }
  } catch (e) { out.textContent += (out.textContent ? '\n' : '') + e.message; }
  finally { mine = null; refresh(); }
};
const finish = async (job, s, photos, got) => {
  const ch = Object.entries(s.changes || {}).map(([t, c]) => '  ' + t + ': ' + c.changed + ' new or changed, ' + c.removed + ' removed').join('\n');
  out.textContent = photos + (photos ? '\n\n' : '') + 'Data file: ' + s.size + ' bytes\nbatch ' + s.batch_no + ' (' + s.kind + (s.kind === 'delta' ? ', built on batch ' + s.base_batch : '') + ')\nexport id: ' + s.export_id + '\nsha256: ' + s.sha256 +
    (s.kind === 'delta' ? '\nChanges since the last confirmed batch:\n' + (ch || '  none') : '') + '\nDownloading...';
  if ((s.waiting || []).includes('db')) await save(job, 'db', '/download', 'export-' + s.export_id.slice(0, 8) + '.bin', s.size, s.sha256);
  const total = (s.packs || []).length, elsewhere = total - got.size;
  out.textContent += '\nDone. This export is 1 data file' + (total ? ' and ' + total + ' photo file(s), named files-batch' + s.batch_no + '-1 to -' + total : '') + '. Upload all of them.'
    + (elsewhere ? '\n' + elsewhere + ' photo file(s) were downloaded earlier in another tab: look in the downloads there.' : '')
    + '\nThe server has deleted its copies.' + (s.files_note ? '\nNote: ' + s.files_note : '');
};
const reason = async (r) => {   // the server explains a 409 itself
  const j = r.status === 409 ? await r.json().catch(() => ({})) : {};
  return j.detail && !/already running/.test(j.detail) ? 'Not started. ' + j.detail : why(r.status);
};
const gated = async (path) => {   // needs the password and a fresh code; answers null (with the reason on screen) when refused
  const r = await call(path, {method: 'POST', body: body()}); clearSecrets();
  if (r.ok) return r.json();
  out.textContent = r.status === 404 ? 'There is nothing running or waiting any more.' : await reason(r);
  refresh();
  return null;
};
const needSecrets = () => {
  if (el('pw').value && el('otp').value) return false;
  out.textContent = 'First type the export password and a fresh code in the two boxes, then press the button again.';
  el('pw').focus();
  return true;
};
el('go').onclick = async () => {
  if (mine) { out.textContent = 'This tab is already making an export. Wait for it to finish.'; return; }
  if (needSecrets()) return;
  out.textContent = 'Starting...';
  const j = await gated('/export');
  if (j) await follow(j.job);
};
el('collect').onclick = async () => {
  if (mine || needSecrets()) return;
  const j = await gated('/current/collect');
  if (j) { out.textContent = ''; await follow(j.job); }
};
el('stop').onclick = async () => {
  if (needSecrets()) return;
  if (await gated('/current/stop')) { out.textContent = 'Asked the export to stop.'; refresh(); }
};
