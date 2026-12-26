// The call list, its results and the email drafts. Every value from the server
// is set as text, never as HTML. Nothing here sends anything: "Open WhatsApp"
// only fills in a message for the person to send from WhatsApp.
'use strict';

const KEY = 'call-app-token';
const SCREENS = {overview: 'Overview', leads: 'Leads', drafts: 'Drafts'};
const ICON = {
  phone: 'M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a1 1 0 0 1-1 1A15 15 0 0 1 4 5a1 1 0 0 1 1-1z',
  arrow: 'M5 12h14M13 6l6 6-6 6',
};
let data = null;
const filter = {q: '', type: '', area: '', status: ''};
const unsaved = new Map();     // lead id -> {status, notes, seen} typed but not saved
const messages = new Map();    // lead id -> WhatsApp message as edited
const SAID_NO = ['not interested', 'do not contact'];
const QUICK = [['Tomorrow', 1], ['In 3 days', 3], ['Next week', 7]];
const NOTED = 'call-app-noted';     // follow-ups already announced, for every tab
let mounted = '', openId = '', drawn = '', popupBroken = false;

// ── Small helpers ──
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return el;
}
function svg(path, box, props) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  el.setAttribute('viewBox', box); el.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', path);
  for (const [k, v] of Object.entries(props || {})) (k === 'stretch' ? el : p).setAttribute(k === 'stretch' ? 'preserveAspectRatio' : k, v);
  el.append(p);
  return el;
}
const icon = name => svg(ICON[name], '0 0 24 24');
const $ = id => document.getElementById(id);
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
const many = (n, one, more) => `${n} ${n === 1 ? one : more}`;
const split = s => (s ? s.split('; ') : []);
const tel = p => 'tel:' + p.replace(/[^\d+]/g, '');
const waLink = (digits, text) => `https://wa.me/${digits}?text=${encodeURIComponent(text)}`;
const stamp = (status, text) => h('span', {className: 'stamp s-' + status.replaceAll(' ', '-')}, text || cap(status));
const place = l => `${cap(l.type)}, ${l.area}`;
const leadOf = id => data.leads.find(l => l.id === id);
const draftOf = id => data.drafts.find(d => d.lead === id);
const CLOSED = ['not interested', 'demo booked'];
const toCall = () => data.leads.filter(l => l.status === 'not called');
// What this page last saw on file: the server refuses to save over anything newer.
const onFile = l => ({status: l.status, notes: l.notes, follow_up_at: l.follow_up_at || null});

// ── Follow-ups: the server keeps UTC, the screen shows the viewer's own time ──
const instant = iso => iso ? Date.parse(iso) : 0;
const hasCome = l => Boolean(l.follow_up_at) && instant(l.follow_up_at) <= Date.now();
const toLocal = iso => iso ? new Date(instant(iso) - new Date(iso).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '';
const fromLocal = value => value ? new Date(value).toISOString() : null;
const atTen = days => { const d = new Date(); d.setDate(d.getDate() + days); d.setHours(10, 0, 0, 0); return d.toISOString(); };
const at = iso => new Date(iso).toLocaleString('en-IN', {weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit',
  ...(new Date(iso).getFullYear() !== new Date().getFullYear() && {year: 'numeric'})});
function dueNow() {
  const midnight = new Date().setHours(24, 0, 0, 0);
  const booked = data.leads.filter(l => l.follow_up_at && !SAID_NO.includes(l.status))
    .sort((a, b) => instant(a.follow_up_at) - instant(b.follow_up_at));
  return {overdue: booked.filter(hasCome), today: booked.filter(l => !hasCome(l) && instant(l.follow_up_at) < midnight)};
}
// Changes when anything shown about follow-ups would.
const dueKey = () => JSON.stringify([new Date().toDateString(),
  data.leads.filter(l => l.follow_up_at).map(l => [l.id, l.status, l.follow_up_at, hasCome(l)])]);

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 4500);
}
async function copy(text, what) {
  try { await navigator.clipboard.writeText(text); toast(what + ' copied'); }
  catch { toast('Your browser blocked copying. Select the text instead.'); }
}

// ── Server ──
function takeToken() {
  const token = new URLSearchParams(location.hash.slice(1)).get('token');
  if (!token) return;
  history.replaceState(null, '', location.pathname);
  sessionStorage.setItem(KEY, token);
}
// On a phone the computer can be asleep or switched off: say so.
const AWAY = "Can't reach the app. Check the computer it runs on is on and awake and the app is still running, then try again.";
function offline(away) {
  $('offline').replaceChildren(...(away ? [h('p', {}, AWAY + ' What you see may be out of date.')] : []));
}
async function api(path, body, read = 'json') {
  let r;
  try {
    r = await fetch(path, {
      method: body ? 'POST' : 'GET', body: body && JSON.stringify(body), cache: 'no-store', credentials: 'omit',
      signal: AbortSignal.timeout?.(20000),
      headers: {Authorization: 'Bearer ' + (sessionStorage.getItem(KEY) || ''), ...(body && {'Content-Type': 'application/json'})},
    });
  } catch { offline(true); throw new Error(AWAY); }
  if (r.status === 401) throw Object.assign(new Error('locked'), {locked: true});
  if (!r.ok) {
    const reply = await r.json().catch(() => ({}));
    // Tailscale answers 502 by itself when the app behind it has stopped.
    const away = !reply.message && r.status >= 500;
    offline(away);
    throw Object.assign(new Error(reply.message || (away ? AWAY : 'Something went wrong. Try again.')), {current: reply.current});
  }
  offline(false);
  return r[read]();
}
let asked = 0, answered = 0;
async function load() {
  const n = ++asked, fresh = await api('/api/leads');
  if (n > answered) { answered = n; data = fresh; }     // a slow older reply never overwrites a newer one
}

function trouble(e) {
  // A revoked link leaves nothing on the screen.
  if (e.locked) { data = null; unsaved.clear(); messages.clear(); sessionStorage.removeItem(KEY); $('banner').replaceChildren(); }
  offline(false);     // this screen says it itself
  mounted = '';
  $('nav').replaceChildren();
  $('main').replaceChildren(h('div', {className: 'wait'},
    h('h1', {}, e.locked ? 'This page is locked' : 'Your leads did not load'),
    h('p', {className: 'lede', style: 'margin:12px auto 24px'}, e.locked
      ? 'Open the private link shown when the app was started, or a newer one if it has been replaced. It unlocks this tab only.' : e.message),
    !e.locked && h('button', {className: 'btn', onclick: start}, 'Try again')));
}

// ── Screens ──
function nav(screen) {
  // The oval the company draws round words on its own site.
  const oval = 'M50 3C22 2 3 8 2 20c-1 13 22 18 49 17 28 0 48-6 47-18C97 7 74 2 44 4M40 5C70 0 99 8 97 21c-1 12-24 17-50 16';
  const [first, ...rest] = data.company.split(' ');
  $('mark').replaceChildren(h('b', {}, first), rest.join(' '));
  if ($('nav').dataset.on === screen && $('nav').firstChild) return;
  $('nav').dataset.on = screen;
  $('nav').replaceChildren(...Object.entries(SCREENS).map(([id, name]) => h('a', {href: '#' + id, 'aria-current': id === screen && 'page'},
    name, id === 'overview' && h('b', {id: 'badge', className: 'badge'}),
    id === screen && svg(oval, '0 0 100 40', {pathLength: 1, stretch: 'none'}))));
}
function badge() {
  const {overdue, today} = dueNow(), n = overdue.length + today.length, el = $('badge');
  el.textContent = n; el.hidden = !n;
  n ? el.parentElement.setAttribute('aria-label', `Overview, ${many(n, 'follow-up', 'follow-ups')} due`)
    : el.parentElement.removeAttribute('aria-label');
  for (const row of [...$('banner').children])     // a banner goes once its follow-up does
    if (!data.leads.some(l => `${l.id}|${l.follow_up_at}` === row.dataset.key)) row.remove();
}

// ── Due list and pop-ups ──
function popupState() {
  if (popupBroken || !window.isSecureContext || !('Notification' in window)) return 'unsupported';
  return {granted: 'on', denied: 'blocked'}[Notification.permission] || 'off';
}
function popups() {
  const state = popupState();
  return h('div', {className: 'popups'},
    state === 'off' && h('button', {type: 'button', className: 'btn', onclick: askPopups}, 'Turn on pop-ups'),
    h('p', {className: 'quiet'}, {
      off: 'Get a pop-up when a follow-up comes due. Pop-ups work only while this app is open.',
      on: 'Pop-ups are on. They work only while this app is open.',
      blocked: "Pop-ups are blocked. Allow notifications for this page in your browser's settings. They work only while this app is open.",
      unsupported: "This browser can't show pop-ups here. A follow-up that comes due shows as a banner instead, only while this app is open.",
    }[state]));
}
function followUps() {
  const {overdue, today} = dueNow(), n = overdue.length + today.length;
  const list = (title, rows) => rows.length > 0 && [h('h3', {}, title), h('ul', {}, rows.map(l => h('li', {},
    h('a', {href: '#leads/' + l.id}, h('strong', {}, l.business), h('span', {}, at(l.follow_up_at))),
    h('button', {type: 'button', className: 'btn', 'aria-label': 'Done: ' + l.business, onclick: e => done(l, e.currentTarget)}, 'Done'))))];
  return h('section', {id: 'due', className: 'due', 'aria-label': 'Follow-ups'},
    h('h2', {tabIndex: -1}, n ? `${many(n, 'follow-up', 'follow-ups')} due` : 'No follow-ups due'),
    !n && h('p', {className: 'quiet'}, 'Set a date on a lead and it shows here on the day.'),
    list('Overdue', overdue), list('Due today', today), popups());
}
function redrawDue() {
  drawn = dueKey();
  badge();
  if (mounted === 'overview') $('due').replaceWith(followUps());
  if (mounted === 'leads') fillLeads(matchMedia('(min-width: 901px)').matches ? openId : current());
}
async function done(l, button) {
  button.disabled = true;
  const seen = {status: l.status, follow_up_at: l.follow_up_at};
  let changed = false;
  try {
    try { await api('/api/leads/' + l.id, {follow_up_at: null, seen}); }
    catch (e) { if (!e.current) throw e; changed = true; }
    await load();
  } catch (e) { button.disabled = false; return e.locked ? trouble(e) : toast('Not saved. ' + e.message); }
  // Text still being typed was written before this press, not before someone else's change.
  const typing = unsaved.get(l.id);
  if (typing && !changed) typing.seen.follow_up_at = null;
  toast(changed ? `Someone else changed ${l.business}. Nothing was removed.` : `Follow-up done: ${l.business}`);
  redrawDue();
  // The open lead is drawn again from what was typed, so nothing is lost.
  if (mounted === 'leads') open(current());
  $('due')?.querySelector('h2').focus();
}
async function askPopups() {
  try { await Notification.requestPermission(); } catch { popupBroken = true; }
  if (mounted === 'overview') $('due').replaceWith(followUps());
  announce();
}
function announce() {
  const state = popupState();
  if (state === 'off' || state === 'blocked') return;
  for (const l of dueNow().overdue) {
    const key = `${l.id}|${l.follow_up_at}`;
    let noted = [];
    try { noted = JSON.parse(localStorage.getItem(NOTED)) || []; } catch { /* unreadable: announce it */ }
    if (noted.includes(key)) continue;
    try { localStorage.setItem(NOTED, JSON.stringify([...noted, key].slice(-500))); } catch { /* storage is off */ }
    popup(l, key);
  }
}
function popup(l, key) {
  if (popupState() === 'on') {
    try {
      const note = new Notification('Follow up: ' + l.business, {body: 'Due ' + at(l.follow_up_at), tag: key});
      note.onclick = () => { window.focus(); location.hash = '#leads/' + l.id; note.close(); };
      return;
    } catch {     // Chrome on Android has Notification but refuses to make one
      popupBroken = true;
      if (mounted === 'overview') $('due').replaceWith(followUps());
    }
  }
  const row = h('p', {}, h('a', {href: '#leads/' + l.id}, `Follow up now: ${l.business}, ${at(l.follow_up_at)}`),
    h('button', {type: 'button', className: 'link', onclick: () => row.remove()}, 'Dismiss'));
  row.dataset.key = key;
  $('banner').append(row);
}
async function tick() {
  if (!data || !mounted) return;
  // Away: carry on with what is on screen, under the notice api() put up.
  try { await load(); } catch (e) { if (e.locked) return trouble(e); }
  if (dueKey() !== drawn) redrawDue();
  announce();
}

function overview() {
  const waiting = toCall(), done = data.leads.length - waiting.length;
  const backs = data.leads.filter(l => l.status === 'call back');
  const count = s => data.leads.filter(l => l.status === s).length;
  const next = waiting[0];
  const go = f => () => Object.assign(filter, {q: '', type: '', area: '', status: ''}, f);
  const most = key => Object.entries(data.leads.reduce((n, l) => ({...n, [l[key]]: (n[l[key]] || 0) + 1}), {}))
    .sort((a, b) => b[1] - a[1]).map(([name]) => name);
  const areas = most('area'), types = most('type');
  const cell = (f, name) => {
    const n = data.leads.filter(l => (!f.type || l.type === f.type) && (!f.area || l.area === f.area)).length;
    return h('td', {}, n ? h('a', {href: '#leads', onclick: go(f), 'aria-label': `${n} ${name}`}, n) : h('span', {className: 'quiet'}, 0));
  };
  return [
    h('h1', {}, !data.leads.length ? 'No leads yet.' : waiting.length ? `${many(waiting.length, 'business', 'businesses')} left to call.` : 'Every business has been called.'),
    h('p', {className: 'lede'}, !data.leads.length ? 'Businesses show here once they are added to the call list.'
      : done ? `${many(done, 'result', 'results')} recorded so far` + (backs.length ? `, ${many(backs.length, 'business wants', 'businesses want')} a call back.` : '.')
      : 'No calls recorded yet. Start with the business below; the list is in order, best lead first.'),
    followUps(),
    h('div', {className: 'over'},
      next && h('article', {className: 'sheet next'},
        h('h2', {}, `Call ${next.business} next`), h('p', {className: 'quiet'}, place(next)),
        h('p', {className: 'why'}, next.reason + '.'),
        h('div', {className: 'row'},
          split(next.phones)[0] && h('a', {className: 'btn solid', href: tel(split(next.phones)[0])}, icon('phone'), 'Call ' + split(next.phones)[0]),
          h('a', {className: 'btn', href: '#leads/' + next.id}, 'Record the result', icon('arrow')))),
      h('section', {className: 'block'}, h('h2', {}, 'Results'),
        h('ul', {className: 'ledger'}, data.statuses.filter(s => s !== 'do not contact').map(s => h('li', {},
          h('a', {href: '#leads', className: count(s) ? '' : 'zero', onclick: go({status: s})}, h('span', {}, cap(s)), h('i'), h('b', {}, count(s))))))),
      backs.length > 0 && h('section', {className: 'block'}, h('h2', {}, 'Call back'),
        h('ul', {className: 'cards'}, backs.map(l => h('li', {}, h('a', {href: '#leads/' + l.id},
          h('strong', {}, l.business), h('span', {}, split(l.phones)[0] || ''), h('span', {className: 'quiet'}, l.notes || 'No notes')))))),
      data.leads.length > 0 && h('section', {className: 'block'}, h('h2', {}, 'Where they are'),
        h('table', {className: 'grid'},
          h('thead', {}, h('tr', {}, h('th', {scope: 'col'}, 'Business'), areas.map(a => h('th', {scope: 'col'}, a)), h('th', {scope: 'col'}, 'All'))),
          h('tbody', {}, types.map(t => h('tr', {}, h('th', {scope: 'row'}, cap(t)), areas.map(a => cell({type: t, area: a}, `${t}, ${a}`)), cell({type: t}, t))),
            h('tr', {}, h('th', {scope: 'row'}, 'All'), areas.map(a => cell({area: a}, a)), cell({}, 'in all'))))))];
}

function matches(l) {
  const q = filter.q.trim().toLowerCase(), digits = q.replace(/\D/g, '');
  return (!filter.type || l.type === filter.type) && (!filter.area || l.area === filter.area)
    && (!filter.status || l.status === filter.status)
    && (!q || [l.business, l.type, l.area, l.emails, l.notes].join(' ').toLowerCase().includes(q)
      || (digits.length > 2 && l.phones.replace(/\s/g, '').includes(digits)));
}
function fillLeads(id) {
  const rows = data.leads.filter(matches);
  $('count').textContent = rows.length === data.leads.length ? many(rows.length, 'business', 'businesses') : `${rows.length} of ${many(data.leads.length, 'business', 'businesses')}`;
  $('list').replaceChildren(...(rows.length ? rows.map(l => h('li', {}, h('a', {href: '#leads/' + l.id, 'aria-current': l.id === id && 'true'},
    h('strong', {}, l.business), stamp(l.status), h('span', {className: 'quiet'}, place(l)), h('span', {className: 'quiet'}, split(l.phones)[0] || 'No phone'),
    l.follow_up_at && h('span', {className: 'follow' + (hasCome(l) ? ' late' : '')}, `${hasCome(l) ? 'Overdue' : 'Follow up'}: ${at(l.follow_up_at)}`))))
    : [h('li', {className: 'empty'}, h('p', {}, data.leads.length ? 'No business matches.' : 'No leads yet.'),
      data.leads.length > 0 && h('button', {className: 'link', onclick: () => { Object.assign(filter, {q: '', type: '', area: '', status: ''}); mounted = ''; route(); }}, 'Clear the search and filters'))]));
}
function leads(id) {
  const pick = (key, label, values) => h('select', {'aria-label': label, onchange: e => { filter[key] = e.target.value; fillLeads(current()); }},
    h('option', {value: ''}, label), [...values].map(v => h('option', {value: v, selected: filter[key] === v}, cap(v))));
  return [
    h('div', {className: 'intro'}, h('h1', {}, 'Leads'), h('p', {className: 'lede'}, 'Best lead first. Businesses that said no, or booked a demo, move to the end.')),
    h('div', {className: 'split', id: 'split'},
      h('section', {'aria-label': 'Businesses'},
        h('div', {className: 'tools'},
          h('input', {type: 'search', placeholder: 'Name, phone or note', 'aria-label': 'Search leads', value: filter.q, oninput: e => { filter.q = e.target.value; fillLeads(current()); }}),
          pick('type', 'Type', new Set(data.leads.map(l => l.type))), pick('area', 'Area', new Set(data.leads.map(l => l.area))),
          pick('status', 'Result', data.statuses.filter(s => s !== 'do not contact'))),
        h('p', {id: 'count', className: 'count', role: 'status'}), h('ul', {id: 'list', className: 'list'})),
      h('div', {className: 'pane', id: 'pane'}))];
}

function whatsapp(l) {
  const open = h('a', {className: 'btn', target: '_blank', rel: 'noopener noreferrer'}, 'Open WhatsApp', icon('arrow'));
  const fill = text => { open.href = waLink(l.whatsapp.digits, text); };
  const text = messages.get(l.id) ?? l.whatsapp.message;
  fill(text);
  return h('section', {className: 'whatsapp'}, h('h3', {}, 'WhatsApp'),
    h('p', {className: 'quiet'}, 'To ' + l.whatsapp.phone),
    h('label', {className: 'notes'}, 'Message',
      h('textarea', {rows: 7, maxLength: 1000, value: text, oninput: e => { messages.set(l.id, e.target.value); fill(e.target.value); }})),
    open,
    h('p', {className: 'quiet'}, 'You press send yourself, in WhatsApp. Not every number is on WhatsApp, a landline for one.'));
}

function record(l) {
  const now = unsaved.get(l.id) || {status: l.status, notes: l.notes, seen: onFile(l)};
  const warn = h('p', {className: 'warn', role: 'alert'}), save = h('button', {type: 'submit'});
  // now.pick is only set once the date is touched: a string, or null to remove it.
  const booked = l.follow_up_at, value = () => now.pick === undefined ? booked : now.pick;
  const moved = () => now.pick !== undefined && instant(now.pick) !== instant(booked);
  const same = () => now.status === l.status && now.notes === l.notes && !moved();
  const when = h('input', {type: 'datetime-local', id: 'follow', max: '9999-12-31T23:59', value: toLocal(value()),
    oninput: e => { if (!e.target.validity.badInput) { now.pick = fromLocal(e.target.value); sync(); } }});
  const choose = iso => { when.value = toLocal(iso); now.pick = iso; sync(); };
  const whenLabel = h('label', {htmlFor: 'follow'}), hint = h('p', {className: 'quiet', role: 'status'});
  const remove = h('button', {type: 'button', className: 'link', onclick: () => choose(null)}, 'Remove date');
  const follow = h('div', {className: 'follow-up'}, whenLabel, when,
    h('div', {className: 'row'}, QUICK.map(([name, days]) =>
      h('button', {type: 'button', className: 'btn', 'aria-label': `${name}, 10 in the morning`, onclick: () => choose(atTen(days))}, name)), remove),
    hint);
  const chat = l.whatsapp && whatsapp(l);
  const clash = h('div', {className: 'clash', role: 'alert'});
  const showClash = () => {
    const theirs = now.conflict;
    clash.hidden = !theirs;
    if (!theirs) return;
    const never = theirs.status === 'do not contact';
    clash.replaceChildren(
      h('h3', {}, 'Not saved: someone else got there first'),
      h('p', {}, 'On file now:'),
      h('dl', {className: 'facts'},
        h('dt', {}, 'Result'), h('dd', {}, cap(theirs.status)),
        h('dt', {}, 'Notes'), h('dd', {className: 'their-notes'}, theirs.notes || 'No notes'),
        h('dt', {}, 'Follow-up'), h('dd', {}, theirs.follow_up_at ? at(theirs.follow_up_at) : 'No date')),
      h('p', {}, never
        ? 'Do not contact is permanent and stays. What you typed is still below; saving keeps your note only.'
        : 'What you typed is still below. Anything you had not changed now shows theirs. Save again to put yours on file.'),
      h('button', {type: 'button', className: 'link', onclick: () => {
        unsaved.delete(l.id);
        if (leadOf(l.id)) open(l.id); else location.hash = '#leads';
      }}, 'Drop mine and keep what is on file'));
  };
  const sync = () => {
    same() ? unsaved.delete(l.id) : unsaved.set(l.id, now);
    const never = now.status === 'do not contact';
    warn.textContent = never ? 'This is permanent. Its numbers and addresses are blocked, and it leaves the call list and the drafts for good.' : '';
    warn.hidden = !never;
    save.className = 'btn ' + (never ? 'red' : 'solid');
    save.textContent = never ? 'Never contact again' : 'Save result';
    save.disabled = same();
    const no = SAID_NO.includes(now.status);
    if (chat) chat.hidden = no;
    follow.hidden = when.disabled = no;     // disabled, so a half-typed date can't block a no
    follow.classList.toggle('wanted', now.status === 'call back');
    whenLabel.textContent = now.status === 'call back' ? 'When will you call back? (optional)' : 'Follow-up date and time (optional)';
    remove.disabled = !value();
    hint.textContent = hasCome(l) && now.status !== l.status && !no && !moved()
      ? 'Saving removes the follow-up that has come due. Pick a new date to keep one.' : '';
    hint.hidden = !hint.textContent;
  };
  // Someone else saved first. Nothing typed is lost; what was not touched follows theirs.
  const conflicted = async theirs => {
    for (const k of ['status', 'notes']) if (now[k] === now.seen[k]) now[k] = theirs[k];
    now.seen = theirs; now.conflict = theirs;
    unsaved.set(l.id, now);
    try { await load(); } catch (err) { if (err.locked) return trouble(err); }
    if (!el.isConnected) return toast(`Not saved: someone else changed ${l.business}. Open it to see.`);
    // A business marked do not contact has left the list: keep this form as it is.
    if (leadOf(l.id)) { redrawDue(); open(l.id); }
    else { radio('do not contact').checked = true; now.status = 'do not contact'; showClash(); sync(); }
    document.querySelector('.clash')?.scrollIntoView({block: 'nearest'});
  };
  const submit = async e => {
    e.preventDefault();
    save.disabled = true; save.textContent = 'Saving…';
    try {
      await api('/api/leads/' + l.id, {status: now.status, notes: now.notes, seen: now.seen,
        ...(moved() && !SAID_NO.includes(now.status) && {follow_up_at: now.pick})});
    } catch (err) {
      if (err.locked) return trouble(err);
      if (err.current) return conflicted(err.current);
      sync(); warn.hidden = false; warn.textContent = 'Not saved. ' + err.message;
      return;
    }
    unsaved.delete(l.id);
    toast(now.status === 'do not contact' ? `${l.business} will not be contacted again` : `Saved: ${l.business}, ${now.status}`);
    try { await load(); } catch (err) { return trouble(err); }
    if (!leadOf(l.id)) location.hash = '#leads';
    else if (current() === l.id) { redrawDue(); open(l.id); $('after')?.focus(); }
    else { mounted = ''; route(); }
  };
  const radio = status => el.querySelector(`input[name=status][value="${status}"]`);
  const next = toCall().find(x => x.id !== l.id), draft = draftOf(l.id);
  const el = h('article', {className: 'sheet record'},
    h('header', {}, h('h2', {}, l.business), h('p', {className: 'quiet'}, place(l)), h('p', {}, l.reason + '.'),
      (dueNow().overdue.includes(l) || dueNow().today.includes(l)) && h('div', {className: 'row booked'},
        h('strong', {}, `${hasCome(l) ? 'Overdue' : 'Due today'}: ${at(booked)}`),
        h('button', {type: 'button', className: 'btn', onclick: e => done(l, e.currentTarget)}, 'Done'))),
    h('section', {}, h('h3', {}, 'Phone'), l.phones
      ? h('ul', {className: 'phones'}, split(l.phones).map(p => h('li', {}, h('a', {href: tel(p)}, p),
        h('button', {type: 'button', className: 'link', 'aria-label': 'Copy ' + p, onclick: () => copy(p, 'Number')}, 'Copy'))))
      : h('p', {className: 'quiet'}, 'No phone number published.')),
    chat,
    h('section', {}, h('form', {className: 'save', onsubmit: submit},
      h('fieldset', {}, h('h3', {id: 'res'}, 'What happened?'),
        h('div', {className: 'marks', role: 'radiogroup', 'aria-labelledby': 'res'}, data.statuses.map(s => h('label', {className: s === 'do not contact' ? 'danger' : ''},
          h('input', {type: 'radio', name: 'status', value: s, checked: s === now.status, onchange: () => { now.status = s; sync(); }}), h('span', {}, cap(s)))))),
      follow,
      clash,
      h('label', {className: 'notes'}, 'Notes',
        h('textarea', {maxLength: 4000, value: now.notes, placeholder: 'Who you spoke to, when to call back', oninput: e => { now.notes = e.target.value; sync(); }})),
      warn,
      h('div', {className: 'row'}, save,
        l.status !== 'not called' && next && h('a', {id: 'after', className: 'btn', href: '#leads/' + next.id}, 'Next: ' + next.business, icon('arrow'))))),
    h('section', {}, h('h3', {}, 'On file'), h('dl', {className: 'facts'},
      h('dt', {}, 'Email'), h('dd', {}, split(l.emails).map(e => h('div', {}, e)), !l.emails && 'None published',
        draft && h('div', {}, h('a', {href: '#drafts/' + l.id}, 'Read the draft'))),
      h('dt', {}, 'Website'), h('dd', {}, web(l.website) || 'None found'),
      h('dt', {}, 'Found on'), h('dd', {}, split(l['source pages']).map(u => h('div', {}, web(u)))),
      h('dt', {}, 'Checked'), h('dd', {}, day(l['date checked'])),
      h('dt', {}, 'Lead score'), h('dd', {}, `${l.score} of 100`))));
  showClash();
  sync();
  return el;
}
const web = u => /^https?:\/\//i.test(u || '') && h('a', {href: u, target: '_blank', rel: 'noopener noreferrer'}, u.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/$/, ''));
const day = d => d ? new Date(d + 'T00:00').toLocaleDateString('en-IN', {day: 'numeric', month: 'long', year: 'numeric'}) : 'Not checked';

function drafts(id) {
  const ok = data.drafts.filter(d => d.approved).length;
  return [
    h('div', {className: 'intro'}, h('h1', {}, 'Email drafts'),
      h('p', {className: 'lede'}, data.drafts.length ? `${ok} of ${data.drafts.length} approved for wording. Nothing has been sent, and nothing can be sent from here.` : 'No drafts yet.')),
    h('div', {className: 'split', id: 'split'},
      h('section', {'aria-label': 'Drafts'}, h('ul', {id: 'list', className: 'list', style: 'border-top:1px solid var(--ink)'})),
      h('div', {className: 'pane', id: 'pane'}))];
}
function fillDrafts(id) {
  $('list').replaceChildren(...data.drafts.map(d => h('li', {}, h('a', {href: '#drafts/' + d.lead, 'aria-current': d.lead === id && 'true'},
    h('strong', {}, leadOf(d.lead).business), h('span', {className: 'quiet'}, d.approved ? 'Approved' : 'To review'),
    h('span', {className: 'quiet', style: 'grid-column:1/-1'}, d.subject)))));
}
function letter(d) {
  return h('article', {className: 'sheet'},
    stamp(d.approved ? 'approved' : 'not-called', d.approved ? 'Wording approved' : 'To review'),
    h('dl', {className: 'letter-head'}, h('dt', {}, 'To'), h('dd', {}, d.to), h('dt', {}, 'Subject'), h('dd', {}, d.subject)),
    h('div', {className: 'letter'}, d.body),
    h('div', {className: 'row letter-foot'},
      h('button', {className: 'btn', onclick: () => copy(d.body, 'Email text')}, 'Copy the text'),
      h('a', {href: '#leads/' + d.lead}, 'Open the lead')));
}

// ── Routing: #overview, #leads, #leads/<id>, #drafts, #drafts/<id> ──
const current = () => location.hash.split('/')[1] || '';
function open(id) {
  const isLead = mounted === 'leads', item = isLead ? leadOf(id) : draftOf(id);
  $('split').classList.toggle('open', Boolean(id && item));
  $('main').classList.toggle('has-open', Boolean(id && item));
  // Beside the list there is always something open; on a phone, only what was tapped.
  const shown = item || (isLead ? data.leads.find(matches) : data.drafts[0]);
  $('pane').replaceChildren(...(shown ? [h('a', {className: 'link back', href: '#' + mounted}, 'Back to the list'), isLead ? record(shown) : letter(shown)] : []));
  openId = shown ? (isLead ? shown.id : shown.lead) : '';
  return openId;
}
function route() {
  if (!data) return;
  const name = location.hash.slice(1).split('/')[0], screen = SCREENS[name] ? name : 'overview', id = current();
  document.title = `${SCREENS[screen]} · ${data.company}`;
  nav(screen);
  badge();
  drawn = dueKey();
  const fresh = mounted !== screen;
  if (fresh) {
    mounted = screen;
    $('main').classList.remove('has-open');
    $('main').replaceChildren(...{overview, leads, drafts}[screen](id));
  }
  if (screen !== 'overview') {
    const shown = open(id), wide = matchMedia('(min-width: 901px)').matches;
    (screen === 'leads' ? fillLeads : fillDrafts)(wide ? shown : id);
  }
  if (fresh || !matchMedia('(min-width: 901px)').matches) scrollTo(0, 0);
}
async function start() {
  // Coming back to a page that can't reach the computer keeps the numbers on screen.
  try { await load(); mounted = ''; route(); announce(); } catch (e) { if (e.locked || !data) trouble(e); }
}

// The program's own source, fetched with the token and handed over as a file.
$('source').addEventListener('click', async () => {
  try {
    const href = URL.createObjectURL(await api('/api/source', undefined, 'blob'));
    h('a', {href, download: 'detective-leads-source.zip'}).click();
    setTimeout(() => URL.revokeObjectURL(href), 10000);
  } catch (e) { toast(e.locked ? 'Open your private link first.' : e.message); }
});

addEventListener('hashchange', () => {
  if (location.hash.includes('token=')) { takeToken(); start(); } else if (location.hash !== '#main') route();
});
addEventListener('beforeunload', e => { if (unsaved.size) e.preventDefault(); });
// Back from a call, or from the other screen: show what is on file now.
document.addEventListener('visibilitychange', () => { if (!document.hidden && data && !unsaved.size) start(); });
setInterval(tick, 20000);
takeToken();
start();
