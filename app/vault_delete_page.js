const token = sessionStorage.getItem('vt_token');
const why = (s) => s === 401 ? 'Not signed in on this page (401). Sign in to the main app in THIS tab, using the SAME address as this page (for example 127.0.0.1:8021, not localhost), then open this page again in the same tab.'
  : s === 403 ? 'Refused (403): the export password or the code was wrong, or that code was already used (wait for a new one), or there were too many tries.'
  : s === 409 ? 'Refused (409): an export is already running, or this action is not allowed right now.' : 'Refused (' + s + ')';
const out = document.getElementById('out');
const done = document.getElementById('done');
if (!token) out.textContent = 'You are not signed in. Sign in to the main app as an admin in THIS browser tab, then open this page again in the same tab.';
const call = (path, body) => fetch('/admin/vault/delete' + path, {
  method: 'POST', headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: JSON.stringify(body)});
const gate = () => ({password: document.getElementById('pw').value, totp: document.getElementById('otp').value});
const clearSecrets = () => { document.getElementById('pw').value = ''; document.getElementById('otp').value = ''; };
const records = (r) => Object.entries(r).map(([kind, why]) => {
  const stay = Object.entries(why).filter(([k]) => k !== 'leaves').sort((a, b) => b[1] - a[1]);
  return '  ' + kind + ': ' + (why.leaves || 0) + ' would go' + (stay.length ? ', ' + stay.reduce((n, x) => n + x[1], 0) + ' stay' : '') + stay.map(([k, n]) => '\n      ' + n + ' stay: ' + k).join('');
}).join('\n');
const lines = (obj) => Object.entries(obj).map(([k, v]) => '  ' + k + ': ' + v).join('\n');

document.getElementById('preview').onclick = async () => {
  out.textContent = 'Checking...';
  const r = await call('/plan', {...gate(), delete_files: document.getElementById('files').checked}); clearSecrets();
  if (!r.ok) { out.textContent = why(r.status); return; }
  const j = await r.json();
  document.getElementById('plan').value = j.plan_id;
  let t = j.can_execute ? 'READY. Nothing has been deleted.\n' : 'BLOCKED. Nothing has been deleted, and nothing can be until this is fixed:\n';
  if (j.blockers.length) t += '\nBlocked because:\n' + j.blockers.map(b => ' - ' + b).join('\n') + '\n';
  if (j.warnings.length) t += '\nNote:\n' + j.warnings.map(b => ' - ' + b).join('\n') + '\n';
  t += '\nConfirmed export batch: ' + j.confirmed_batch + '\nRecords untouched for ' + j.keep_days + ' days or more may go.\n\nWhat would happen:\n' + (records(j.records) || '  nothing') + '\n\nWould delete (rows in each table):\n' + lines(j.will_delete);
  t += '\n\nStored photo/document files: ' + j.stored_files + (j.delete_stored_files ? ' (would be deleted)' : ' (would stay)');
  t += '\n\nOther tables, not touched (rows now):\n' + lines(j.will_not_touch);
  t += '\n\nEarliest time this preview can be used: ' + j.earliest_execute_at + '\n\nAfter it:\n' + j.after_it.map(b => ' - ' + b).join('\n');
  out.textContent = t;
};

document.getElementById('go').onclick = async () => {
  done.textContent = 'Working... (the tables are briefly locked)';
  const r = await call('/execute', {...gate(), plan_id: document.getElementById('plan').value.trim(),
    phrase: document.getElementById('typed').value, backups_understood: document.getElementById('backups').checked}); clearSecrets();
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { done.textContent = 'Not deleted. ' + (r.status === 401 || r.status === 403 ? why(r.status) : (j.error || j.detail || 'refused') + ' (' + r.status + ')'); return; }
  done.textContent = 'DELETED ' + j.rows_total + ' rows in ' + j.seconds + ' s.\n\n' + lines(j.deleted) +
    '\n\nStored files: ' + j.stored_files.deleted + ' deleted, ' + j.stored_files.failed + ' failed' +
    (j.stored_files.failed ? ' (retry later: they are kept on a list)' : '') + '\n' + (j.space.note || 'Disk space was reclaimed.');
};
