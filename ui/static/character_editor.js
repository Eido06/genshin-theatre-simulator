/* Character editor front end. Plain DOM, no framework, no build step -- the
 * same stack the season editor uses, for the same reason (this has to still
 * work in six months untouched).
 *
 * Two structural rules carried over from the season editor, both learned the
 * hard way there:
 *
 *   - The pane re-renders only when the SHAPE changes (switching view, adding
 *     or removing an artifact, applying an import). Typing never re-renders --
 *     it mutates state and refreshes the derivation panel and the footer --
 *     because re-rendering an input while it has focus throws the caret away,
 *     and watching build_rv move while you type the substat that moved it is
 *     the entire point of computing strength at edit time.
 *
 *   - A control whose commit REPLACES a container re-reads that container at
 *     commit time rather than closing over a render-time snapshot. The season
 *     editor's nameListCard did the latter and silently dropped five of six
 *     names. Here that applies to the artifact and tag lists.
 */

'use strict';

const state = {
  doc: null,
  vocab: null,
  season: null,
  view: { kind: 'overview' },
  dirty: false,
  validation: { errors: [], warnings: [] },
  loadNotes: [],
  rows: [],
  sort: { key: 'name', dir: 1 },
  filter: '',
  importPlan: null,
  importAccept: {},
  lastSave: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};

async function api(path, body) {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({ error: 'bad response from the editor server' }));
  if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function toast(msg, kind) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast' + (kind ? ' ' + kind : '');
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { t.hidden = true; }, kind === 'bad' ? 9000 : 4000);
}

function markDirty() {
  state.dirty = true;
  $('#dirtyBadge').hidden = false;
}

const fmt = (v, places = 3) => (v === null || v === undefined ? '—'
  : typeof v === 'number' ? (Number.isInteger(v) ? String(v) : v.toFixed(places))
  : typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v));

const splitList = (s) => String(s || '').split(',').map((x) => x.trim()).filter(Boolean);

/* ------------------------------------------------------------------ boot */

async function boot() {
  const data = await api('/api/load');
  state.doc = data.doc;
  state.vocab = data.vocab;
  state.season = data.season;
  state.loadNotes = data.notes || [];
  $('#filePath').textContent = `${data.path}  →  ${data.roster_path}`;
  const sb = $('#seasonBadge');
  if (data.season.error) {
    sb.textContent = 'no season — checks off';
    sb.classList.remove('badge-muted');
  } else {
    sb.textContent = `${data.season.name} · ${data.season.elements.join('/')}`;
  }
  const dl = $('#setList');
  dl.innerHTML = '';
  for (const s of state.vocab.known_sets) dl.appendChild(el('option')).value = s;

  renderSidebar();
  await refreshRows();
  render();
  revalidate();
}

/* --------------------------------------------------------------- sidebar */

function renderSidebar() {
  const nav = $('#sidebar');
  nav.innerHTML = '';
  nav.appendChild(el('div', 'nav-group', 'Views'));
  nav.appendChild(navItem('Roster overview', '1', { kind: 'overview' }));
  nav.appendChild(navItem('Import from GO', '3', { kind: 'import' }));

  nav.appendChild(el('div', 'nav-group', `Characters (${state.doc.characters.length})`));
  const q = state.filter.toLowerCase();
  for (const c of state.doc.characters) {
    if (q && !c.name.toLowerCase().includes(q)) continue;
    const item = navItem(c.name, '', { kind: 'character', name: c.name });
    if (!c.owned) item.style.opacity = '.5';
    nav.appendChild(item);
  }
  const add = el('button', 'nav-item');
  add.appendChild(el('span', 'nav-num', '+'));
  add.appendChild(el('span', 'nav-name', 'Add character'));
  add.onclick = addCharacter;
  nav.appendChild(add);
}

function navItem(label, numText, view) {
  const b = el('button', 'nav-item');
  b.appendChild(el('span', 'nav-num', numText));
  b.appendChild(el('span', 'nav-name', label));
  if (sameView(view, state.view)) b.classList.add('active');
  b.onclick = () => { state.view = view; renderSidebar(); render(); };
  return b;
}

const sameView = (a, b) => a.kind === b.kind && a.name === b.name;

/* ------------------------------------------------------------------ pane */

function render() {
  const pane = $('#pane');
  pane.innerHTML = '';
  const inner = el('div', 'pane-inner');
  pane.appendChild(inner);
  if (state.view.kind === 'overview') renderOverview(inner);
  else if (state.view.kind === 'import') renderImport(inner);
  else renderDetail(inner, state.view.name);
}

/* -------------------------------------------------------- view 1: table */

const COLUMNS = [
  { k: 'name', label: 'Character', cls: 'nm' },
  { k: 'rarity', label: '★', num: true },
  { k: 'role', label: 'Role' },
  { k: 'archetype', label: 'Archetype' },
  { k: 'level', label: 'Lv', num: true },
  { k: 'constellation', label: 'C', num: true },
  { k: 'talent_avg', label: 'Tal', num: true },
  { k: 'weapon_quality', label: 'Wpn', num: true },
  { k: 'kit_quality', label: 'Kit', num: true },
  { k: 'build_rv', label: 'build_rv', num: true, bar: [0.3, 1.3] },
  { k: 'main_stat_weight', label: 'main_stat', num: true, bar: [0, 1] },
  { k: 'set_quality', label: 'set', num: true, bar: [0.7, 1.0] },
  { k: 'crit_value', label: 'crit_value', num: true },
  { k: 'er_ok', label: 'er_ok' },
  { k: 'offense', label: 'Offense', num: true },
  { k: 'sustain', label: 'Sustain', num: true },
];

function renderOverview(root) {
  root.appendChild(el('h1', 'pane-title', 'Roster overview'));
  const sub = el('p', 'pane-sub');
  sub.textContent = state.season.error
    ? `Season unavailable (${state.season.error}) — eligibility columns are off.`
    : `${state.rows.filter((r) => r.eligible).length} of ${state.rows.length} characters are `
      + `eligible for ${state.season.name} (${state.season.elements.join('/')}); `
      + `min_cast ${state.season.min_cast}, max_cast ${state.season.max_cast}. `
      + `Click a row to edit. Every number here is the calculator's, not a stored one.`;
  root.appendChild(sub);

  const tools = el('div', 'table-tools');
  const search = el('input', 'input search');
  search.placeholder = 'Filter by name, element, role, tag…';
  search.value = state.filter;
  search.oninput = () => { state.filter = search.value; drawTable(); renderSidebar(); };
  tools.appendChild(search);
  for (const [key, label] of [['all', 'All'], ['eligible', 'Eligible only'],
                              ['flagged', 'Flagged only']]) {
    const b = el('button', 'btn btn-small' + (state.scope === key || (!state.scope && key === 'all') ? ' btn-primary' : ''), label);
    b.onclick = () => { state.scope = key; render(); };
    tools.appendChild(b);
  }
  root.appendChild(tools);

  const wrap = el('div', 'card');
  wrap.style.overflowX = 'auto';
  const table = el('table', 'rtable');
  const thead = el('thead');
  const tr = el('tr');
  for (const col of COLUMNS) {
    const th = el('th', col.num ? 'num' : '');
    th.textContent = col.label;
    if (state.sort.key === col.k) {
      th.classList.add('sorted');
      th.appendChild(el('span', 'arrow', state.sort.dir > 0 ? ' ▲' : ' ▼'));
    }
    th.onclick = () => {
      if (state.sort.key === col.k) state.sort.dir *= -1;
      else state.sort = { key: col.k, dir: col.k === 'name' ? 1 : -1 };
      drawTable();
    };
    tr.appendChild(th);
  }
  thead.appendChild(tr);
  table.appendChild(thead);
  table.appendChild(el('tbody'));
  wrap.appendChild(table);
  root.appendChild(wrap);
  drawTable();
}

function visibleRows() {
  const q = state.filter.toLowerCase();
  let rows = state.rows.filter((r) => !q
    || r.name.toLowerCase().includes(q) || r.element.includes(q)
    || r.role.includes(q) || r.archetype.includes(q)
    || (r.tags || []).some((t) => t.includes(q)));
  if (state.scope === 'eligible') rows = rows.filter((r) => r.eligible);
  if (state.scope === 'flagged') rows = rows.filter((r) => (r.flags || []).some((f) => f.level !== 'info'));
  const { key, dir } = state.sort;
  return rows.sort((a, b) => {
    const x = a[key], y = b[key];
    if (x === y) return a.name.localeCompare(b.name);
    if (x === null || x === undefined) return 1;
    if (y === null || y === undefined) return -1;
    return (typeof x === 'string' ? x.localeCompare(y) : (x > y ? 1 : -1)) * dir;
  });
}

function drawTable() {
  const tbody = $('.rtable tbody');
  if (!tbody) return;
  // Re-header so the sort arrow follows the click without a full re-render.
  $$('.rtable th').forEach((th, i) => {
    th.classList.toggle('sorted', COLUMNS[i].k === state.sort.key);
    const old = th.querySelector('.arrow');
    if (old) old.remove();
    if (COLUMNS[i].k === state.sort.key) {
      th.appendChild(el('span', 'arrow', state.sort.dir > 0 ? ' ▲' : ' ▼'));
    }
  });
  tbody.innerHTML = '';
  for (const r of visibleRows()) {
    const tr = el('tr');
    if (!r.owned) tr.classList.add('unowned');
    if (!r.eligible) tr.classList.add('ineligible');
    for (const col of COLUMNS) {
      const td = el('td', col.num ? 'num' : (col.cls || ''));
      if (col.k === 'name') {
        td.appendChild(el('span', `el el-${r.element}`));
        td.appendChild(document.createTextNode(r.name));
        if (r.is_opening) td.appendChild(el('span', 'pip pip-open', 'opening'));
        if (r.is_special_guest) td.appendChild(el('span', 'pip pip-guest', 'guest'));
        if (r.is_trial) td.appendChild(el('span', 'pip pip-trial', 'trial'));
        if (!r.owned) td.appendChild(el('span', 'pip', 'not owned'));
        const bad = (r.flags || []).filter((f) => f.level === 'bad').length;
        const warn = (r.flags || []).filter((f) => f.level === 'warn').length;
        if (bad) td.appendChild(el('span', 'pip pip-bad', `${bad}`));
        else if (warn) td.appendChild(el('span', 'pip pip-warn', `${warn}`));
      } else if (col.k === 'er_ok') {
        td.textContent = r.er_ok ? 'ok' : 'FALSE';
        td.style.color = r.er_ok ? '' : 'var(--bad)';
      } else if (col.k === 'source') {
        td.textContent = r.source;
      } else {
        td.textContent = fmt(r[col.k], col.k === 'talent_avg' ? 1 : 3);
        if (col.bar && typeof r[col.k] === 'number') {
          const [lo, hi] = col.bar;
          const bar = el('span', 'bar');
          const i = el('i');
          i.style.width = `${Math.max(0, Math.min(1, (r[col.k] - lo) / (hi - lo))) * 100}%`;
          bar.appendChild(i);
          td.appendChild(bar);
        }
      }
      tr.appendChild(td);
    }
    tr.onclick = () => { state.view = { kind: 'character', name: r.name }; renderSidebar(); render(); };
    tbody.appendChild(tr);
  }
  if (!tbody.children.length) {
    const tr = el('tr');
    const td = el('td', '', 'nothing matches this filter');
    td.colSpan = COLUMNS.length;
    tr.appendChild(td);
    tbody.appendChild(tr);
  }
}

async function refreshRows() {
  try {
    const data = await api('/api/overview', { doc: state.doc });
    state.rows = data.rows;
  } catch (exc) {
    state.rows = [];
    toast(String(exc.message || exc), 'bad');
  }
}

/* ------------------------------------------------------- view 2: detail */

function findChar(name) {
  return state.doc.characters.find((c) => c.name === name);
}

/* Read/write a dotted path, so one binding covers weapon.quality and
   talents.skill without a special case per nested field. */
function getPath(obj, path) {
  return path.split('.').reduce((o, k) => (o === null || o === undefined ? o : o[k]), obj);
}
function setPath(obj, path, value) {
  const keys = path.split('.');
  const last = keys.pop();
  let cur = obj;
  for (const k of keys) {
    if (cur[k] === null || typeof cur[k] !== 'object') cur[k] = {};
    cur = cur[k];
  }
  cur[last] = value;
}

function renderDetail(root, name) {
  const c = findChar(name);
  if (!c) { root.appendChild(el('p', 'pane-sub', `no character named ${name}`)); return; }

  root.appendChild(el('h1', 'pane-title', name));
  const sub = el('p', 'pane-sub');
  sub.textContent = 'Everything about one character. The panel on the right recomputes on '
    + 'every edit — that is what "strength is calculated when editing finishes, not '
    + 'during the simulation" buys you.';
  root.appendChild(sub);

  const node = $('#tpl-detail').content.cloneNode(true);
  root.appendChild(node);
  const form = $('.detail-form', root);

  fillSelect($('[data-f="element"]', form), state.vocab.elements);
  fillSelect($('[data-f="rarity"]', form), state.vocab.rarities.map(String));
  fillSelect($('[data-f="role"]', form), state.vocab.roles);
  fillSelect($('[data-f="archetype"]', form), Object.keys(state.vocab.archetypes));

  bindFields(form, c);
  renderArtifacts($('[data-slot="artifacts"]', form), c);
  renderTags($('[data-slot="tags"]', form), c);
  renderUnlocks($('[data-slot="unlocks"]', form), c);
  renderUnconverted($('[data-slot="unconverted"]', form), c);
  renderArchetypeNote(form, c);
  renderSeasonFlags(form, c);

  $('[data-act="remove"]', form).onclick = () => removeCharacter(c.name);
  $('[data-act="add-artifact"]', form).onclick = () => {
    const used = new Set((c.artifacts || []).map((p) => p.slot));
    const slot = state.vocab.slots.find((s) => !used.has(s)) || 'flower';
    c.artifacts = [...(c.artifacts || []), {
      slot, set: '', level: 20, rarity: 5,
      main: state.vocab.slot_main_stats[slot][0], substats: {},
    }];
    markDirty(); render();
  };
  $('[data-act="clear-artifacts"]', form).onclick = () => {
    c.artifacts = null; markDirty(); render();
  };

  refreshDerived();
}

function fillSelect(sel, options) {
  sel.innerHTML = '';
  for (const o of options) {
    const opt = el('option', '', o);
    opt.value = o;
    sel.appendChild(opt);
  }
}

/* One binding for every [data-f] control in a subtree. Numeric fields keep
   their empty string as null rather than 0 -- er_requirement and
   talent_avg_override both mean "unset" when blank, and writing 0 there would
   be a real, silent change of meaning. */
function bindFields(root, obj) {
  for (const input of $$('[data-f]', root)) {
    const path = input.dataset.f;
    const val = getPath(obj, path);
    if (input.type === 'checkbox') {
      input.checked = !!val;
    } else if (path === 'preferred_sets' || path === 'buff_elements') {
      input.value = (val || []).join(', ');
    } else {
      input.value = val === null || val === undefined ? '' : val;
    }
    const commit = () => {
      let out;
      if (input.type === 'checkbox') out = input.checked;
      else if (path === 'preferred_sets' || path === 'buff_elements') out = splitList(input.value);
      else if (input.type === 'number') out = input.value === '' ? null : Number(input.value);
      else out = input.value;
      if (path === 'rarity') out = Number(input.value);
      setPath(obj, path, out);
      markDirty();
      if (path === 'name') { renderSidebar(); state.view = { kind: 'character', name: out }; }
      refreshDerived();
      revalidate();
    };
    input.oninput = commit;
    input.onchange = commit;
  }
}

function renderArtifacts(root, c) {
  root.innerHTML = '';
  const pieces = c.artifacts || [];
  if (!pieces.length) {
    root.appendChild(msg('info', 'No artifact data. build_roster passes this character’s '
      + '`unconverted` hand values through verbatim instead of scoring them against an '
      + 'empty set.'));
    return;
  }
  const order = state.vocab.slots;
  pieces.sort((a, b) => order.indexOf(a.slot) - order.indexOf(b.slot));
  for (const piece of pieces) {
    const card = el('div', 'art');
    const head = el('div', 'art-head');

    head.appendChild(labeled('slot', selectFor(state.vocab.slots, piece.slot, (v) => {
      piece.slot = v;
      const allowed = state.vocab.slot_main_stats[v];
      if (!allowed.includes(piece.main)) piece.main = allowed[0];
      markDirty(); render();
    })));
    head.appendChild(labeled('set', inputFor(piece.set, 'text', (v) => { piece.set = v; commitPiece(c); }, 'setList')));
    head.appendChild(labeled('main', selectFor(state.vocab.slot_main_stats[piece.slot], piece.main,
      (v) => { piece.main = v; commitPiece(c); })));
    head.appendChild(labeled('+lv', inputFor(piece.level, 'number', (v) => { piece.level = Number(v) || 0; commitPiece(c); })));
    head.appendChild(labeled('rarity', inputFor(piece.rarity, 'number', (v) => { piece.rarity = Number(v) || 5; commitPiece(c); })));
    const del = el('button', 'btn btn-ghost btn-danger', '×');
    del.title = 'Remove this piece';
    del.onclick = () => {
      // Re-read the container at commit time; never splice a render-time copy.
      c.artifacts = (c.artifacts || []).filter((p) => p !== piece);
      if (!c.artifacts.length) c.artifacts = null;
      markDirty(); render();
    };
    head.appendChild(del);
    card.appendChild(head);

    const subs = el('div', 'art-subs');
    const entries = Object.entries(piece.substats || {});
    for (let i = 0; i < 4; i++) {
      const [key, value] = entries[i] || ['', ''];
      const row = el('div', 'art-sub');
      const sel = selectFor(['', ...state.vocab.substats], key, (v) => {
        const next = {};
        for (const [k2, v2] of Object.entries(piece.substats || {})) if (k2 !== key) next[k2] = v2;
        if (v) next[v] = value === '' ? 0 : Number(value);
        piece.substats = next;
        markDirty(); render();
      });
      const num = inputFor(value, 'number', (v) => {
        if (!key) return;
        piece.substats = { ...piece.substats, [key]: Number(v) || 0 };
        commitPiece(c);
      });
      num.step = '0.1';
      row.appendChild(sel);
      row.appendChild(num);
      subs.appendChild(row);
      if (key && state.vocab.max_substat_roll[key]) {
        row.title = `${(Number(value) / state.vocab.max_substat_roll[key]).toFixed(2)} rolls `
          + `(max single roll ${state.vocab.max_substat_roll[key]})`;
      }
    }
    card.appendChild(subs);
    const rvline = el('div', 'rv');
    rvline.textContent = Object.entries(piece.substats || {})
      .map(([k, v]) => `${k} ${v} = ${(v / (state.vocab.max_substat_roll[k] || 1)).toFixed(2)} RV`)
      .join('   ·   ') || 'no substats rolled';
    card.appendChild(rvline);
    root.appendChild(card);
  }
}

function commitPiece(_c) { markDirty(); refreshDerived(); revalidate(); }

function labeled(label, node) {
  const wrap = el('label', 'field', label);
  wrap.appendChild(node);
  return wrap;
}
function selectFor(options, value, onchange) {
  const sel = el('select', 'input');
  fillSelect(sel, options);
  sel.value = value === null || value === undefined ? '' : value;
  sel.onchange = () => onchange(sel.value);
  return sel;
}
function inputFor(value, type, oninput, listId) {
  const inp = el('input', 'input');
  inp.type = type;
  if (listId) inp.setAttribute('list', listId);
  inp.value = value === null || value === undefined ? '' : value;
  inp.oninput = () => oninput(inp.value);
  return inp;
}

function renderTags(root, c) {
  root.innerHTML = '';
  const groups = { live: [], inert: [], derived: [] };
  for (const [tag, info] of Object.entries(state.vocab.tags)) groups[info.kind].push([tag, info]);
  const titles = {
    live: 'Live — engine.py or policies.py reads these',
    inert: 'Recorded but NOT modelled — changes no simulated outcome',
    derived: 'Derived — emitted by the calculator, not hand-set',
  };
  for (const kind of ['live', 'inert', 'derived']) {
    const g = el('div', 'taggroup');
    g.appendChild(el('div', 'taggroup-h', titles[kind]));
    const tags = el('div', 'tags');
    for (const [tag, info] of groups[kind]) {
      const on = (c.tags || []).includes(tag);
      const chip = el('button', `chip ${kind === 'inert' ? 'inert' : ''} ${on ? 'on' : ''}`, tag);
      chip.title = info.desc;
      chip.onclick = () => {
        const cur = new Set(c.tags || []);
        if (cur.has(tag)) cur.delete(tag); else cur.add(tag);
        c.tags = [...cur];
        markDirty(); render(); revalidate();
      };
      tags.appendChild(chip);
    }
    g.appendChild(tags);
    root.appendChild(g);
  }
  const note = el('div', 'hint');
  note.textContent = 'Hover a tag for what reads it. An unknown tag is a hard validation '
    + 'error, so a tag cannot enter the data without something being taught to read it.';
  root.appendChild(note);
}

function renderUnlocks(root, c) {
  root.innerHTML = '';
  for (const key of state.vocab.kit_unlock_keys) {
    const info = state.vocab.kit_unlocks[key];
    const eligible = info.eligible.includes(c.name);
    const row = el('div', 'rx');
    const left = el('div');
    left.appendChild(el('div', 'rx-name', info.label));
    const note = el('div', 'rx-note' + (eligible ? '' : ' blocked'));
    note.textContent = eligible ? info.desc
      : `${c.name} has no ${info.label}. Ticking it is a hard validation error.`;
    left.appendChild(note);
    row.appendChild(left);
    const lab = el('label', 'check');
    const box = el('input');
    box.type = 'checkbox';
    box.checked = !!(c.kit_unlocks || {})[key];
    box.disabled = !eligible && !(c.kit_unlocks || {})[key];
    box.onchange = () => {
      c.kit_unlocks = { ...(c.kit_unlocks || {}), [key]: box.checked };
      markDirty(); refreshDerived(); revalidate();
    };
    lab.appendChild(box);
    lab.appendChild(document.createTextNode(' unlocked'));
    row.appendChild(lab);
    root.appendChild(row);
  }
}

function renderUnconverted(root, c) {
  root.innerHTML = '';
  if (!c.unconverted) {
    root.appendChild(el('div', 'hint', 'No pre-calculator values recorded for this character.'));
    return;
  }
  const used = !(c.artifacts && c.artifacts.length);
  root.appendChild(msg(used ? 'warn' : 'info', used
    ? 'These values are IN USE: with no artifact data, build_roster passes them straight '
      + 'through to roster.json.'
    : 'Not in use — artifacts are present, so the derived values win. Kept as an audit '
      + 'trail and a one-flag revert (python -m tools.build_roster --prefer-unconverted).'));
  const pre = el('pre', 'explain', JSON.stringify(c.unconverted, null, 2));
  root.appendChild(pre);
}

function renderArchetypeNote(form, c) {
  const slot = $('[data-slot="archetypeNote"]', form);
  const a = state.vocab.archetypes[c.archetype];
  slot.textContent = a
    ? `${a.description} ER requirement ${a.er_requirement.toFixed(2)}. Archetype is about `
      + `what their ARTIFACTS should say; role is about what they do for the team. Those `
      + `genuinely come apart (Furina is a subdps built as an hp_scaler).`
    : `Unknown archetype ${c.archetype}.`;
}

function renderSeasonFlags(form, c) {
  const slot = $('[data-slot="seasonFlags"]', form);
  if (state.season.error) { slot.textContent = ''; return; }
  const bits = [];
  if (state.season.opening_characters.includes(c.name)) {
    bits.push('One of this season’s six Opening Characters — the run starts with them.');
  }
  if (state.season.special_guests.includes(c.name)) {
    bits.push('Special Guest: off-element by design, and buff effects on them are doubled.');
  }
  const eligible = c.owned && (state.season.elements.includes(c.element)
    || state.season.special_guests.includes(c.name));
  bits.push(eligible
    ? 'Eligible for this season, so this character is in roster.json.'
    : 'NOT eligible this season (wrong element, or not owned) — kept in characters.json, '
      + 'filtered out of roster.json at build time.');
  bits.push('is_opening / is_special_guest are stamped from season.json on every build, '
    + 'never stored here — that is how they cannot go stale across a season change.');
  slot.textContent = bits.join(' ');
}

/* ------------------------------------------- the derivation panel (view 2) */

const refreshDerived = debounce(async () => {
  const slot = $('[data-slot="derived"]');
  if (!slot || state.view.kind !== 'character') return;
  const c = findChar(state.view.name);
  if (!c) return;
  let d;
  try {
    d = await api('/api/derive', { character: c });
  } catch (exc) {
    slot.innerHTML = '';
    slot.appendChild(msg('bad', String(exc.message || exc)));
    return;
  }
  slot.innerHTML = '';

  const five = el('div', 'derived-card');
  five.appendChild(el('h3', '', 'What the simulator consumes'));
  const grid = el('div', 'fivegrid');
  const rf = d.roster_fields;
  // A value that was NOT derived is labelled on the value itself, not only in
  // the flag list below. A silently defaulted er_ok is the most consequential
  // invisible number in this pipeline (CLAUDE.md Invariant 7 / build_roster's
  // FIELD_SOURCES), so it does not get to look like a measurement.
  const prov = d.provenance || {};
  const SRC_NOTE = {
    hand: 'not derived — `unconverted` hand value',
    assumed: 'not derived, no hand value — ASSUMED',
    unconverted: 'no artifacts — passed through',
  };
  const cells = [
    ['build_rv', fmt(rf.build_rv), ''],
    ['main_stat_weight', fmt(rf.main_stat_weight ?? 1.0), ''],
    ['set_quality', fmt(rf.set_quality ?? 1.0), ''],
    ['crit_value', rf.crit_value === undefined ? '— (not read for this role)' : fmt(rf.crit_value), ''],
    ['er_ok', (rf.er_ok === false ? 'FALSE' : 'ok'), rf.er_ok === false ? 'bad' : ''],
    ['kit_quality', fmt(rf.kit_quality ?? 1.0), ''],
  ];
  for (const [k, v, cls] of cells) {
    const src = prov[k];
    const note = SRC_NOTE[src];
    const cell = el('div', `five ${cls || (src === 'assumed' ? 'bad' : note ? 'warn' : '')}`);
    cell.appendChild(el('div', 'k', k));
    cell.appendChild(el('div', 'v', v));
    if (note) cell.appendChild(el('div', 'srcnote', note));
    grid.appendChild(cell);
  }
  five.appendChild(grid);
  five.appendChild(el('div', 'hint',
    `Source: ${d.source === 'artifacts' ? 'derived from the artifacts above'
      : 'passed through from `unconverted` — no artifact data'}. `
    + 'These are the exact keys build_roster writes into roster.json.'));
  slot.appendChild(five);

  for (const f of d.flags) {
    slot.appendChild(msg(f.level === 'bad' ? 'bad' : f.level === 'warn' ? 'warn' : 'info', f.text));
  }

  slot.appendChild(termsCard('Offense', d.offense, d.matches_engine));
  slot.appendChild(termsCard('Sustain', d.sustain, d.matches_engine));

  if (!d.matches_engine) {
    slot.appendChild(msg('bad', 'This decomposition does not multiply out to '
      + 'engine.char_offense/char_sustain. That means the editor and the fight model have '
      + 'drifted apart — trust the engine number, and fix ui/character_schema.py.'));
  }

  if (d.detail) {
    const card = el('div', 'derived-card');
    card.appendChild(el('h3', '', 'Stat totals behind the five fields'));
    const t = el('table', 'terms');
    const rows = [
      ['CR total', `${(d.detail.total_cr * 100).toFixed(1)}%`],
      ['CD total', `${(d.detail.total_cd * 100).toFixed(1)}%`],
      ['ER total', `${(d.detail.total_er * 100).toFixed(1)}%`],
      ['weighted rolls', fmt(d.detail.weighted_rv, 2)],
      ['benchmark', fmt(d.detail.benchmark, 1)],
      ['raw build_rv', fmt(d.detail.raw_build_rv)],
      ['pieces equipped', `${d.detail.n_pieces}/5`],
      ['er_ok derivable', d.detail.er_derivable ? 'yes' : 'no — fallback used'],
      ['set_quality derivable', d.detail.set_quality_derivable ? 'yes'
        : `no — fallback used (would score up to ${fmt(d.detail.set_quality_ceiling)} if preferred_sets were named)`],
    ];
    for (const [k, v] of rows) {
      const tr = el('tr');
      tr.appendChild(el('td', 'tk', k));
      tr.appendChild(el('td', 'tv', v));
      t.appendChild(tr);
    }
    card.appendChild(t);
    slot.appendChild(card);
  }

  const log = el('div', 'derived-card');
  log.appendChild(el('h3', '', 'Step by step'));
  log.appendChild(el('pre', 'explain', d.strength_explain.join('\n')));
  slot.appendChild(log);
}, 60);

function termsCard(title, block, ok) {
  const card = el('div', 'derived-card' + (ok ? '' : ' mismatch'));
  card.appendChild(el('h3', '', `${title} — ${block.engine.toFixed(3)}`));
  const t = el('table', 'terms');
  for (const term of block.terms) {
    const tr = el('tr', Math.abs(term.v - 1) < 1e-9 ? 'dulls' : '');
    tr.appendChild(el('td', 'tk', term.k));
    tr.appendChild(el('td', 'tv', term.v.toFixed(4)));
    t.appendChild(tr);
    const why = el('tr');
    const td = el('td', 'why', term.why);
    td.colSpan = 2;
    why.appendChild(td);
    t.appendChild(why);
  }
  const tot = el('tr', 'total');
  tot.appendChild(el('td', 'tk', 'product'));
  tot.appendChild(el('td', 'tv', block.total.toFixed(4)));
  t.appendChild(tot);
  card.appendChild(t);
  return card;
}

/* ------------------------------------------------------- view 3: import */

function renderImport(root) {
  root.appendChild(el('h1', 'pane-title', 'Import from Genshin Optimizer'));
  const sub = el('p', 'pane-sub');
  sub.textContent = 'Re-runnable by design: an import updates the characters already here, '
    + 'never duplicates them, and never touches a field you entered by hand. Review the '
    + 'diff before anything is applied.';
  root.appendChild(sub);

  const own = el('div', 'card');
  own.appendChild(el('h3', '', 'Who owns what'));
  const table = el('table', 'own-table');
  const head = el('tr');
  for (const h of ['Fields', 'Owner', 'Imported by default', 'Why']) head.appendChild(el('th', '', h));
  table.appendChild(head);
  for (const g of state.vocab.import_ownership) {
    const tr = el('tr');
    tr.appendChild(el('td', 'mono', g.fields.join(', ')));
    const owner = el('td', g.owner === 'go' ? 'own-go' : g.owner === 'user' ? 'own-user' : 'own-suspect');
    owner.textContent = g.owner === 'go' ? 'Genshin Optimizer'
      : g.owner === 'user' ? 'You' : 'GO (bulk-defaulted — suspect)';
    tr.appendChild(owner);
    tr.appendChild(el('td', '', g.default_on ? 'yes' : (g.owner === 'user' ? 'never' : 'no — opt in per character')));
    tr.appendChild(el('td', '', g.why));
    table.appendChild(tr);
  }
  own.appendChild(table);
  root.appendChild(own);

  const card = el('div', 'card');
  card.appendChild(el('h3', '', 'Paste the export, or a path to it'));
  const area = el('textarea', 'paste-area');
  area.placeholder = 'Paste the whole GOOD JSON here, or just the path to the .json file…';
  area.rows = 4;
  card.appendChild(area);
  const bar = el('div', 'row');
  const go = el('button', 'btn btn-primary btn-small', 'Show me the diff');
  go.onclick = async () => {
    try {
      state.importPlan = await api('/api/import/plan', { doc: state.doc, text: area.value });
      state.importAccept = {};
      for (const r of state.importPlan.rows) {
        state.importAccept[r.name] = r.changes
          .filter((c) => state.importPlan.default_groups.includes(c.group))
          .map((c) => c.group);
      }
      render();
    } catch (exc) { toast(String(exc.message || exc), 'bad'); }
  };
  bar.appendChild(go);
  card.appendChild(bar);
  root.appendChild(card);

  if (!state.importPlan) return;
  const plan = state.importPlan;
  const summary = el('div', 'card');
  summary.appendChild(el('h3', '', 'Diff'));
  summary.appendChild(el('p', 'hint',
    `${plan.source.format} v${plan.source.version}: ${plan.source.characters} characters, `
    + `${plan.source.artifacts} artifacts, ${plan.source.weapons} weapons. `
    + `${plan.rows.length} character(s) would change; ${plan.unmatched.length} are not in `
    + `the export and keep everything they have; ${plan.in_export_only.length} are in the `
    + `export but not in characters.json (nothing is created — add them by hand, with `
    + `the archetype and kit_quality only you can supply).`));

  for (const row of plan.rows) {
    const box = el('div', 'diff-row');
    const head = el('div', 'row');
    head.appendChild(el('span', 'diff-name', row.name));
    head.appendChild(el('span', 'spacer'));
    box.appendChild(head);
    for (const ch of row.changes) {
      const line = el('div', 'diff-change');
      const lab = el('label', 'check');
      const box2 = el('input');
      box2.type = 'checkbox';
      box2.checked = (state.importAccept[row.name] || []).includes(ch.group);
      box2.onchange = () => {
        const cur = new Set(state.importAccept[row.name] || []);
        if (box2.checked) cur.add(ch.group); else cur.delete(ch.group);
        state.importAccept[row.name] = [...cur];
      };
      lab.appendChild(box2);
      lab.appendChild(el('span', 'g', ch.group));
      line.appendChild(lab);
      const vals = el('div');
      vals.appendChild(el('div', 'diff-b', `− ${fmt(ch.before)}`));
      vals.appendChild(el('div', 'diff-a', `+ ${fmt(ch.after)}`));
      if (ch.note) vals.appendChild(el('div', 'diff-note', ch.note));
      line.appendChild(vals);
      box.appendChild(line);
    }
    summary.appendChild(box);
  }

  const apply = el('button', 'btn btn-primary', 'Apply ticked changes');
  apply.onclick = async () => {
    try {
      const out = await api('/api/import/apply', { doc: state.doc, accept: state.importAccept });
      state.doc = out.doc;
      state.importPlan = null;
      markDirty();
      await refreshRows();
      state.view = { kind: 'overview' };
      renderSidebar(); render(); revalidate();
      toast(out.log.length ? `applied: ${out.log.join('; ')}` : 'nothing ticked', 'good');
    } catch (exc) { toast(String(exc.message || exc), 'bad'); }
  };
  const foot = el('div', 'row');
  foot.appendChild(apply);
  foot.appendChild(el('span', 'hint', 'Nothing is written to disk yet — this only changes '
    + 'the in-editor document. Save when you are happy with it.'));
  summary.appendChild(foot);
  root.appendChild(summary);
}

/* ------------------------------------------------------- add / remove */

function addCharacter() {
  let name = 'New character';
  let n = 1;
  while (findChar(name)) name = `New character ${++n}`;
  state.doc.characters.push({
    name, go_key: '', element: 'hydro', rarity: 5, role: 'dps', weapon_type: '',
    owned: true, is_trial: false, is_support_cast: false,
    level: 90, constellation: 0, talents: { auto: 8, skill: 8, burst: 8 },
    talent_avg_override: null,
    weapon: { name: '', refinement: 1, level: 90, quality: 0.7 },
    kit_quality: 1.0, kit_unlocks: { witchs_revelation: false, hexerei: false },
    archetype: 'crit_dps', archetype_reviewed: false, er_requirement: null,
    preferred_sets: [], nonartifact_crit: { cr: 0.05, cd: 0.5 }, nonartifact_er: 1.0,
    artifacts: null, unconverted: null, tags: [], buff_elements: [],
  });
  markDirty();
  state.view = { kind: 'character', name };
  renderSidebar(); render(); revalidate();
}

function removeCharacter(name) {
  if (!confirm(`Remove ${name} from characters.json? This is your account data.`)) return;
  state.doc.characters = state.doc.characters.filter((c) => c.name !== name);
  markDirty();
  state.view = { kind: 'overview' };
  renderSidebar(); render(); revalidate(); refreshRows().then(drawTable);
}

/* ------------------------------------------------------------- footer */

const revalidate = debounce(async () => {
  try {
    state.validation = await api('/api/validate', { doc: state.doc });
  } catch (exc) {
    state.validation = { errors: [String(exc.message || exc)], warnings: [] };
  }
  renderFooter();
}, 150);

function renderFooter() {
  const { errors, warnings } = state.validation;
  const sum = $('#footerSummary');
  sum.innerHTML = '';
  if (errors.length) {
    sum.appendChild(el('span', 'bad-dot', '● '));
    sum.appendChild(document.createTextNode(`${errors.length} error(s) — saving is blocked`));
  } else if (warnings.length) {
    sum.appendChild(el('span', 'warn-dot', '● '));
    sum.appendChild(document.createTextNode(`no errors · ${warnings.length} warning(s)`));
  } else {
    sum.appendChild(el('span', 'ok-dot', '● '));
    sum.appendChild(document.createTextNode('no errors, no warnings'));
  }
  const body = $('#footerBody');
  body.innerHTML = '';
  for (const note of state.loadNotes) body.appendChild(issue('note', note));
  for (const e of errors) body.appendChild(issue('err', e));
  for (const w of warnings) body.appendChild(issue('warn', w));
  if (state.lastSave) body.appendChild(state.lastSave);
  $('#saveBtn').disabled = errors.length > 0;
}

function issue(kind, text) {
  const row = el('div', `issue ${kind}`);
  row.appendChild(el('span', 'issue-tag', kind === 'err' ? 'error' : kind));
  row.appendChild(el('span', 'issue-body', text));
  return row;
}

function msg(kind, text) {
  return el('div', `msg msg-${kind === 'bad' ? 'bad' : kind === 'warn' ? 'warn' : 'info'}`, text);
}

/* --------------------------------------------------------------- saving */

async function save() {
  let res;
  try {
    res = await api('/api/save', { doc: state.doc });
  } catch (exc) { toast(String(exc.message || exc), 'bad'); return; }
  if (!res.ok) {
    state.validation = { errors: res.errors, warnings: res.warnings };
    renderFooter();
    toast('not saved — fix the errors below', 'bad');
    return;
  }
  state.dirty = false;
  $('#dirtyBadge').hidden = true;
  state.lastSave = saveReport(res);
  await refreshRows();
  render();
  renderFooter();
  $('#footer').classList.add('open');
  toast(res.roster.identical
    ? 'saved — roster.json regenerated, byte-identical to before'
    : `saved — roster.json regenerated, ${res.diff.changed.length} character(s) moved`, 'good');
}

function saveReport(res) {
  const box = el('div', 'issue');
  const body = el('div', 'issue-body saved-diff');
  box.appendChild(el('span', 'issue-tag', 'saved'));
  body.appendChild(el('div', '',
    `${res.characters.path} (${res.characters.count} characters, ${res.characters.bytes} bytes) `
    + `→ backup ${res.characters.backup || 'none'}`));
  body.appendChild(el('div', '',
    `${res.roster.path} REGENERATED by the calculator (${res.roster.count} eligible, `
    + `${res.n_derived} derived from artifacts) → backup ${res.roster.backup || 'none'}`));
  const d = res.diff;
  if (!d.changed.length && !d.added.length && !d.removed.length) {
    body.appendChild(el('div', 'ok-dot', '● no derived field changed'));
  } else {
    if (d.added.length) body.appendChild(el('div', '', `added to roster: ${d.added.join(', ')}`));
    if (d.removed.length) body.appendChild(el('div', '', `dropped from roster: ${d.removed.join(', ')}`));
    for (const row of d.changed) {
      const line = el('div', '');
      line.appendChild(el('b', '', row.name + ': '));
      line.appendChild(document.createTextNode(row.fields.map((f) =>
        `${f.field} ${fmt(f.before)} → ${fmt(f.after)}`
        + (f.delta === null ? '' : ` (${f.delta > 0 ? '+' : ''}${f.delta})`)).join(', ')));
      body.appendChild(line);
    }
  }
  box.appendChild(body);
  return box;
}

/* ----------------------------------------------------------------- wiring */

$('#saveBtn').onclick = save;
$('#reloadBtn').onclick = async () => {
  if (state.dirty && !confirm('Discard unsaved edits and re-read the file?')) return;
  state.dirty = false;
  $('#dirtyBadge').hidden = true;
  state.lastSave = null;
  await boot();
};
$('#closeBtn').onclick = async () => {
  if (state.dirty && !confirm('Close without saving?')) return;
  try { await api('/api/quit'); } catch (_) { /* the server is going away */ }
  document.body.innerHTML = '<div style="padding:40px;font:14px system-ui;color:#8d95a8">'
    + 'Editor closed. You can close this tab.</div>';
};
$('#footerToggle').onclick = () => $('#footer').classList.toggle('open');
window.addEventListener('beforeunload', (e) => { if (state.dirty) e.preventDefault(); });

boot().catch((exc) => {
  document.body.innerHTML = '';
  const box = el('div', 'msg msg-bad', String(exc.message || exc));
  box.style.margin = '40px';
  document.body.appendChild(box);
});
