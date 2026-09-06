/* Season editor front end. Plain DOM, no framework, no build step.
 *
 * One structural rule worth keeping: the pane is re-rendered only when the
 * SHAPE changes (switching act, adding/removing an opponent, applying a paste).
 * Typing never re-renders -- it mutates state and refreshes just the derived
 * strip and the footer -- because re-rendering an input while it has focus
 * throws the caret away, and the whole point of the live preview is to watch a
 * number move while you type in the field next to it.
 */

'use strict';

const state = {
  season: null,
  vocab: null,
  roster: null,
  reactions: [],
  view: { kind: 'season' },
  dirty: false,
  validation: { errors: [], warnings: [] },
  loadNotes: [],
};

const $ = (sel, root = document) => root.querySelector(sel);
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

const num = (v) => {
  if (v === '' || v === null || v === undefined) return '';
  const n = Number(v);
  return Number.isNaN(n) ? v : n;
};

/* ------------------------------------------------------------------ boot */

async function boot() {
  const data = await api('/api/load');
  state.season = data.season;
  state.vocab = data.vocab;
  state.roster = data.roster;
  state.loadNotes = data.notes || [];
  $('#filePath').textContent = data.path;
  const rb = $('#rosterBadge');
  if (data.roster.error) {
    rb.textContent = 'no roster — preview off';
    rb.classList.remove('badge-muted');
  } else {
    rb.textContent = `roster: ${data.roster.count}`;
  }
  renderSidebar();
  render();
  revalidate();
}

/* --------------------------------------------------------------- sidebar */

function renderSidebar() {
  const nav = $('#sidebar');
  nav.innerHTML = '';
  nav.appendChild(el('div', 'nav-group', 'Season'));
  nav.appendChild(navItem('Setup & elements', '', { kind: 'season' }));

  nav.appendChild(el('div', 'nav-group', 'Acts'));
  for (const act of state.season.acts) {
    const item = navItem(act.name || '(unnamed)', String(act.index), { kind: 'act', index: act.index });
    if (act.is_boss) item.insertBefore(el('span', 'nav-boss', '★'), item.lastChild);
    nav.appendChild(item);
  }

  nav.appendChild(el('div', 'nav-group', 'Arcana'));
  nav.appendChild(navItem(`Challenges (${(state.season.arcana || []).length})`, '', { kind: 'arcana' }));
}

function navItem(label, numText, view) {
  const b = el('button', 'nav-item');
  b.appendChild(el('span', 'nav-num', numText));
  b.appendChild(el('span', 'nav-name', label));
  if (sameView(view, state.view)) b.classList.add('active');
  b.onclick = () => { state.view = view; renderSidebar(); render(); };
  return b;
}

const sameView = (a, b) => a.kind === b.kind && a.index === b.index;

/* ------------------------------------------------------------------ pane */

function render() {
  const pane = $('#pane');
  pane.innerHTML = '';
  const inner = el('div', 'pane-inner');
  pane.appendChild(inner);
  pane.scrollTop = 0;

  for (const note of state.loadNotes) inner.appendChild(msg('info', note));

  if (state.view.kind === 'season') renderSeasonPane(inner);
  else if (state.view.kind === 'arcana') renderArcanaPane(inner);
  else renderActPane(inner, state.season.acts.find((a) => a.index === state.view.index));
}

function msg(kind, text) {
  return el('div', 'msg msg-' + (kind === 'info' ? 'info' : kind === 'bad' ? 'bad' : 'warn'), text);
}

function titleBlock(parent, title, sub) {
  parent.appendChild(el('h2', 'pane-title', title));
  if (sub) parent.appendChild(el('p', 'pane-sub', sub));
}

/* --------------------------------------------------------- season pane */

function renderSeasonPane(root) {
  titleBlock(root, 'Season setup',
    'The three elements decide which Brilliant Blessing reactions exist, which roster tags ' +
    'still do anything, and which characters survive the build-time season filter. Changing ' +
    'them is allowed and never blocked — the consequences are listed below instead.');

  const card = el('div', 'card');
  card.appendChild(el('h3', null, 'Identity'));
  const nameField = field('season name', textInput(state.season.name || '', (v) => {
    state.season.name = v; markDirty(); revalidate();
  }));
  card.appendChild(nameField);

  const grid = el('div', 'grid-3');
  grid.style.marginTop = '12px';
  for (let i = 0; i < 3; i++) {
    const sel = el('select', 'input');
    for (const e of state.vocab.elements) {
      const o = el('option', null, e);
      o.value = e;
      if ((state.season.elements || [])[i] === e) o.selected = true;
      sel.appendChild(o);
    }
    sel.onchange = () => {
      state.season.elements = state.season.elements || [];
      state.season.elements[i] = sel.value;
      markDirty();
      revalidate();
      render();
    };
    grid.appendChild(field(`element ${i + 1}`, sel));
  }
  card.appendChild(grid);

  const casts = el('div', 'grid-2');
  casts.style.marginTop = '12px';
  casts.appendChild(field('min cast (roster minimum)', numInput(state.season.min_cast ?? 28, (v) => {
    state.season.min_cast = v; markDirty(); revalidate();
  })));
  casts.appendChild(field('max cast', numInput(state.season.max_cast ?? 32, (v) => {
    state.season.max_cast = v; markDirty(); revalidate();
  })));
  card.appendChild(casts);
  root.appendChild(card);

  root.appendChild(nameListCard('Opening Characters',
    `Exactly ${state.vocab.n_opening}. They start the run and carry the Fantastical Blessing. ` +
    'Use the name exactly as it appears in the roster — that is the join key.',
    () => state.season.opening_characters || [],
    (list) => { state.season.opening_characters = list; },
    state.vocab.n_opening));

  root.appendChild(nameListCard('Special Guests',
    'Off-element characters allowed in anyway; buff effects on them count double. These are ' +
    'what let an act require a reaction the season’s own elements cannot produce.',
    () => state.season.special_guests || [],
    (list) => { state.season.special_guests = list; }, null));

  const rx = el('div', 'card');
  rx.appendChild(el('h3', null, 'Consequences of these elements'));
  rx.appendChild(el('div', 'hint',
    'Live from engine.season_reaction_pairs and the roster on disk — see the panel at the ' +
    'bottom of the window for the full list of warnings.'));
  const box = el('div');
  box.style.marginTop = '10px';
  for (const row of state.reactions) {
    const line = el('div', 'rx');
    const left = el('div');
    left.appendChild(el('div', 'rx-name', row.label));
    left.appendChild(el('div', 'rx-pair', row.pair.join(' + ')));
    if (!row.available) left.appendChild(el('div', 'rx-note blocked', row.unavailable_note));
    line.appendChild(left);
    const marks = el('div', 'rx-pair');
    marks.textContent =
      (row.in_season_elements ? '✓ season pair' : '· off-season') +
      (row.roster_can_field === null ? '' : row.roster_can_field ? '  ✓ roster can field' : '  ✗ roster cannot field');
    line.appendChild(marks);
    box.appendChild(line);
  }
  rx.appendChild(box);
  root.appendChild(rx);
}

/* `read` must be a FUNCTION returning the current array, not the array itself.
 *
 * This cost a real season edit once: `commit` REPLACES state.season's array, so
 * an array captured at render time goes stale the moment any field is edited.
 * Every input then rebuilt from that same stale snapshot and set only its own
 * index, so typing a new six-name cast saved just the last name touched and
 * silently discarded the other five. Reading through `read()` at commit time is
 * what makes each edit build on the previous one.
 *
 * Empty entries are also no longer filtered per keystroke -- dropping them here
 * shifted every later index while the user was still typing, so clearing a
 * field to retype it re-pointed the inputs after it. They are stripped once, on
 * save.
 */
function nameListCard(title, sub, read, commit, fixed) {
  const card = el('div', 'card');
  card.appendChild(el('h3', null, title));
  card.appendChild(el('div', 'hint', sub));
  const wrap = el('div', 'grid-3');
  wrap.style.marginTop = '12px';

  const dl = el('datalist');
  dl.id = 'roster-names-' + title.replace(/\W/g, '');
  for (const n of (state.roster.names || [])) {
    const o = el('option');
    o.value = n;
    dl.appendChild(o);
  }
  card.appendChild(dl);

  const n = fixed || read().length;
  for (let i = 0; i < n; i++) {
    const inp = textInput(read()[i] || '', (v) => {
      const next = read().slice();
      while (next.length <= i) next.push('');
      next[i] = v;
      commit(next);
      markDirty();
      revalidate();
    });
    inp.setAttribute('list', dl.id);
    inp.placeholder = 'character name';
    wrap.appendChild(inp);
  }
  card.appendChild(wrap);

  if (!fixed) {
    const add = el('button', 'btn btn-small', '+ add');
    add.style.marginTop = '10px';
    add.onclick = () => { commit(read().concat([''])); markDirty(); render(); };
    card.appendChild(add);
  }
  return card;
}

/* ------------------------------------------------------------- act pane */

function renderActPane(root, act) {
  if (!act) { root.appendChild(msg('bad', 'act not found')); return; }

  titleBlock(root, `Act ${act.index}`,
    'Each opponent below is one battle card. The act presents a weighted random subset per ' +
    'attempt, and the team is chosen after seeing which ones are on offer.');

  const head = el('div', 'card');
  const row = el('div', 'row');
  const nameIn = textInput(act.name || '', (v) => { act.name = v; markDirty(); renderSidebar(); revalidate(); });
  nameIn.className = 'input input-title';
  row.appendChild(nameIn);
  const boss = el('label', 'check');
  const cb = el('input');
  cb.type = 'checkbox';
  cb.checked = !!act.is_boss;
  cb.onchange = () => { act.is_boss = cb.checked; markDirty(); renderSidebar(); revalidate(); };
  boss.appendChild(cb);
  boss.appendChild(el('span', null, 'boss act (checkpoint)'));
  row.appendChild(boss);
  head.appendChild(row);
  root.appendChild(head);

  root.appendChild(pasteCard(act));

  for (let i = 0; i < act.opponents.length; i++) {
    root.appendChild(opponentCard(act, i));
  }

  const add = el('button', 'btn', '+ add opponent to this pool');
  add.onclick = () => {
    act.opponents.push({
      name: 'New opponent', enemy_level: 90, total_hp: 3.0, enemy_count: 1,
      objective: 'dps', tags: [], weight: 1.0,
    });
    markDirty();
    render();
    revalidate();
  };
  root.appendChild(add);
}

/* -------------------------------------------------------- opponent card */

function opponentCard(act, idx) {
  const opp = act.opponents[idx];
  const node = $('#tpl-opponent').content.firstElementChild.cloneNode(true);

  const objSel = $('[data-f="objective"]', node);
  for (const o of state.vocab.objectives) {
    const opt = el('option', null, o);
    opt.value = o;
    if ((opp.objective || 'dps') === o) opt.selected = true;
    objSel.appendChild(opt);
  }

  for (const inp of node.querySelectorAll('[data-f]')) {
    const f = inp.dataset.f;
    const cur = opp[f];
    inp.value = cur === undefined || cur === null ? (f === 'weight' ? 1 : '') : cur;
    inp.addEventListener('input', () => {
      opp[f] = inp.type === 'number' ? num(inp.value) : inp.value;
      markDirty();
      refreshDerived(node, opp);
      revalidate();
    });
    if (inp.tagName === 'SELECT') {
      inp.addEventListener('change', () => { refreshDerived(node, opp); revalidate(); });
    }
  }

  $('[data-act="remove"]', node).onclick = () => {
    if (act.opponents.length === 1) {
      toast('An act needs at least one opponent in its pool.', 'bad');
      return;
    }
    act.opponents.splice(idx, 1);
    markDirty();
    render();
    revalidate();
  };

  renderReactions(node, opp);
  renderTags(node, opp);
  refreshDerived(node, opp);
  return node;
}

/* ------------------------------------------------------- reaction control */

function reactionLevel(opp, row) {
  const tags = opp.tags || [];
  if (row.hard && tags.includes(row.hard)) return 'hard';
  if (row.soft && tags.includes(row.soft)) return 'soft';
  return 'off';
}

function setReactionLevel(opp, row, level) {
  opp.tags = (opp.tags || []).filter((t) => t !== row.soft && t !== row.hard);
  if (level === 'soft' && row.soft) opp.tags.push(row.soft);
  if (level === 'hard' && row.hard) opp.tags.push(row.hard);
}

function renderReactions(node, opp) {
  const slot = $('[data-slot="reactions"]', node);
  slot.innerHTML = '';
  slot.appendChild(el('div', 'hint',
    '"Helps" is a bonus on an otherwise normal fight. "Required" applies HARD_GATE_PENALTY ' +
    '(×0.3 offense) to every team that cannot produce the reaction — near-unwinnable, ' +
    'not merely harder. They are different mechanisms; picking the wrong one silently makes ' +
    'a boss trivial or impossible.'));

  for (const row of state.reactions) {
    const line = el('div', 'rx' + (row.available ? '' : ' disabled'));
    const left = el('div');
    left.appendChild(el('div', 'rx-name', row.label));
    left.appendChild(el('div', 'rx-pair', row.pair.join(' + ') +
      (row.in_season_elements ? '' : '  (not a season pair — needs a special guest)')));

    const cur = reactionLevel(opp, row);
    if (!row.available) {
      left.appendChild(el('div', 'rx-note blocked', row.unavailable_note));
    } else {
      if (cur === 'soft' && row.soft_note) left.appendChild(el('div', 'rx-note', row.soft_note));
      if (cur === 'hard' && row.hard_note) left.appendChild(el('div', 'rx-note', row.hard_note));
      if (cur === 'hard' && row.roster_can_field === false) {
        left.appendChild(el('div', 'rx-note blocked',
          'The roster on disk cannot field these elements at all — every team would take the penalty.'));
      }
    }
    line.appendChild(left);

    const seg = el('div', 'seg');
    for (const [level, label] of [['off', 'off'], ['soft', 'helps'], ['hard', 'required']]) {
      const b = el('button', cur === level ? 'on' : '', label);
      b.dataset.level = level;
      const tag = level === 'soft' ? row.soft : level === 'hard' ? row.hard : 'off';
      const missing = level !== 'off' && !tag;
      b.disabled = !row.available || missing;
      if (missing) b.title = (level === 'soft' ? row.soft_note : row.hard_note) || 'no engine tag for this';
      else if (tag !== 'off') b.title = (state.vocab.tags[tag] || {}).desc || '';
      b.onclick = () => {
        setReactionLevel(opp, row, level);
        markDirty();
        renderReactions(node, opp);
        renderTags(node, opp);
        refreshDerived(node, opp);
        revalidate();
      };
      seg.appendChild(b);
    }
    line.appendChild(seg);
    slot.appendChild(line);
  }
}

/* -------------------------------------------------------------- tag chips */

const TAG_GROUPS = [
  ['difficulty', 'Difficulty — feeds engine.act_requirements'],
  ['matchup', 'Matchup — bonuses and penalties in team_scores'],
  ['inert', 'Recorded but not modelled — changes no simulated outcome'],
];

function renderTags(node, opp) {
  const slot = $('[data-slot="tags"]', node);
  slot.innerHTML = '';
  // Reaction tags live in the two-level control above; showing them here too
  // would let the same fact be set two ways with no indication they are linked.
  const reactionTags = new Set();
  for (const row of state.reactions) {
    if (row.soft) reactionTags.add(row.soft);
    if (row.hard) reactionTags.add(row.hard);
  }

  for (const [kind, heading] of TAG_GROUPS) {
    const names = Object.keys(state.vocab.tags)
      .filter((t) => state.vocab.tags[t].kind === kind && !reactionTags.has(t));
    if (!names.length) continue;
    const g = el('div', 'taggroup');
    g.appendChild(el('div', 'taggroup-h', heading));
    const wrap = el('div', 'tags');
    for (const t of names) {
      const info = state.vocab.tags[t];
      const on = (opp.tags || []).includes(t);
      const chip = el('button', `chip ${kind}` + (on ? ' on' : ''), info.label);
      chip.title = `${t}\n\n${info.desc}`;
      chip.onclick = () => {
        opp.tags = on ? (opp.tags || []).filter((x) => x !== t) : (opp.tags || []).concat([t]);
        markDirty();
        renderTags(node, opp);
        refreshDerived(node, opp);
        revalidate();
      };
      wrap.appendChild(chip);
    }
    g.appendChild(wrap);
    slot.appendChild(g);
  }
}

/* --------------------------------------------------------- derived strip */

const analyzeFor = new WeakMap();
const analyzeSeq = new WeakMap();

function refreshDerived(node, opp) {
  let run = analyzeFor.get(node);
  if (!run) {
    run = debounce(() => doAnalyze(node, opp), 220);
    analyzeFor.set(node, run);
  }
  run();
}

async function doAnalyze(node, opp) {
  const slot = $('[data-slot="derived"]', node);
  // Requests are debounced but still overlap, and the server may answer them
  // out of order. A live preview that can show a stale number is worse than no
  // live preview, so a late response for a superseded request is dropped.
  const seq = (analyzeSeq.get(node) || 0) + 1;
  analyzeSeq.set(node, seq);
  try {
    const r = await api('/api/analyze', { opponent: opp, season: state.season });
    if (analyzeSeq.get(node) !== seq) return;
    if (!r.preview) throw new Error('the editor server returned no preview');
    slot.innerHTML = '';
    const grid = el('div', 'derived-grid');
    grid.appendChild(stat('offense required', r.offense_req.toFixed(2)));
    grid.appendChild(stat('survival required', r.survival_req.toFixed(2)));

    const pv = r.preview;
    if (pv && pv.error) {
      grid.appendChild(stat('best team', '—', pv.error));
      slot.appendChild(grid);
      return;
    }
    const best = pv.teams[0];
    grid.appendChild(stat('best team p', (best.p * 100).toFixed(1) + '%', null, pClass(best.p)));
    grid.appendChild(stat('offense ratio',
      best.off_credit === null || best.off_credit === undefined
        ? best.off_ratio.toFixed(2)
        : `${best.off_ratio.toFixed(2)} → ${best.off_credit.toFixed(2)}`,
      best.off_credit === null || best.off_credit === undefined
        ? null
        : 'survival fight: offense is capped to a band, not a gate'));
    grid.appendChild(stat('survival ratio', best.sus_ratio.toFixed(2)));
    slot.appendChild(grid);

    // Which of the two scalars actually decides this fight (Invariant 3). Said
    // in words rather than recomputed: the objective alone determines it, so
    // this needs no thresholds copied out of engine.py.
    slot.appendChild(el('div', 'stat-note',
      (opp.objective || 'dps') === 'survival'
        ? 'Survival fight: SUSTAIN gates the outcome. Offense only matters while it is ' +
          'low enough to be a liability — above that it is capped (the → value above), so ' +
          'raising total_hp here mostly moves the survival side, not the offense side.'
        : 'DPS fight: OFFENSE gates the outcome. Sustain only drags it down while the team ' +
          'is fragile; past that it stops mattering, so enemy_level and total_hp are the ' +
          'levers here.'));

    for (const t of pv.teams) {
      const line = el('div', 'team-line');
      line.appendChild(el('span', 'team-p', (t.p * 100).toFixed(1).padStart(5) + '%  '));
      const b = el('b', null, t.members.join(', '));
      line.appendChild(b);
      if (t.stella) line.appendChild(el('span', 'dim', '   ★ stella'));
      slot.appendChild(line);
    }
    slot.appendChild(el('div', 'derived-src',
      `engine.act_requirements + GreedyTeamPolicy.rank over ${pv.n_searched} teams from all ` +
      `${state.roster.count} roster characters at Blessing Level ${pv.blessing_level} (roster ` +
      `size only, no boons). Everyone is fieldable here, so this is the roster’s best case, ` +
      `not a run outcome.`));
  } catch (err) {
    if (analyzeSeq.get(node) !== seq) return;
    slot.innerHTML = '';
    slot.appendChild(el('div', 'msg msg-bad', String(err.message || err)));
  }
}

function pClass(p) {
  return p >= 0.85 ? 'good' : p >= 0.5 ? 'warn' : 'bad';
}

function stat(k, v, note, cls) {
  const box = el('div');
  box.appendChild(el('div', 'stat-k', k));
  box.appendChild(el('div', 'stat-v' + (cls ? ' ' + cls : ''), v));
  if (note) box.appendChild(el('div', 'stat-note', note));
  return box;
}

/* ------------------------------------------------------------ paste card */

function pasteCard(act) {
  const card = el('div', 'card');
  const det = el('details', 'sub');
  det.style.borderTop = '0';
  det.style.marginTop = '0';
  det.style.paddingTop = '0';
  det.appendChild(el('summary', null, 'Paste a lineup from the wiki'));

  const body = el('div');
  body.style.marginTop = '11px';
  body.appendChild(el('div', 'hint',
    'Paste the enemy lineup as it appears on the wiki — names, levels, counts. ' +
    'Every line is reported back with what was recognised and what was not; nothing is ' +
    'dropped silently. The wiki does not publish HP in this simulator’s units (summed ' +
    'wave HP in millions), so total_hp stays a hand-calibrated estimate — set it below and ' +
    'watch the live preview.'));

  const ta = el('textarea', 'paste-area');
  ta.placeholder = 'Ruin Grader\tLv. 85\t×2\nRuin Drake: Earthguard\tLv. 85\t×2';
  ta.style.marginTop = '10px';
  body.appendChild(ta);

  const row = el('div', 'row');
  row.style.marginTop = '10px';
  const modeSel = el('select', 'input');
  modeSel.style.width = '260px';
  for (const [v, label] of [['one', 'the whole block is ONE battle card'],
                            ['each', 'each line is its own battle card']]) {
    const o = el('option', null, label);
    o.value = v;
    modeSel.appendChild(o);
  }
  row.appendChild(modeSel);
  const parseBtn = el('button', 'btn btn-small', 'Parse');
  row.appendChild(parseBtn);
  const addBtn = el('button', 'btn btn-small btn-primary', 'Add to this act');
  addBtn.disabled = true;
  row.appendChild(addBtn);
  body.appendChild(row);

  const out = el('div');
  body.appendChild(out);
  det.appendChild(body);
  card.appendChild(det);

  let parsed = null;
  parseBtn.onclick = async () => {
    out.innerHTML = '';
    try {
      parsed = await api('/api/paste', { text: ta.value, mode: modeSel.value });
    } catch (err) {
      out.appendChild(msg('bad', String(err.message || err)));
      return;
    }
    for (const n of parsed.notes) out.appendChild(msg('warn', n));

    const table = el('table', 'parse-table');
    const head = el('tr');
    for (const h of ['line', 'name', 'level', 'count', 'HP (millions)', 'notes']) {
      head.appendChild(el('th', null, h));
    }
    table.appendChild(head);
    for (const p of parsed.lines) {
      const tr = el('tr');
      tr.appendChild(el('td', 'miss', p.raw.trim()));
      tr.appendChild(el('td', p.name ? '' : 'miss', p.name || '—'));
      tr.appendChild(el('td', p.enemy_level === null ? 'miss' : '', p.enemy_level ?? '—'));
      tr.appendChild(el('td', p.enemy_count === null ? 'miss' : '', p.enemy_count ?? '—'));
      tr.appendChild(el('td', p.total_hp === null ? 'miss' : '',
        p.total_hp === null ? 'not published' : p.total_hp.toPrecision(4)));
      tr.appendChild(el('td', 'miss', p.notes.join(' ') || ''));
      table.appendChild(tr);
    }
    out.appendChild(table);

    const preview = el('div', 'hint');
    preview.textContent = `Will add ${parsed.opponents.length} opponent(s): ` +
      parsed.opponents.map((o) => `${o.name || '(unnamed)'} ` +
        `[lv ${o.enemy_level ?? 'unchanged'}, x${o.enemy_count ?? 1}, ` +
        `hp ${o.total_hp === undefined ? 'YOU MUST SET THIS' : o.total_hp.toPrecision(3)}]`).join('  |  ');
    out.appendChild(preview);
    addBtn.disabled = false;
  };

  addBtn.onclick = () => {
    if (!parsed) return;
    for (const o of parsed.opponents) {
      const clean = Object.assign({}, o);
      delete clean._notes;
      act.opponents.push(Object.assign(
        { name: '', enemy_level: 90, total_hp: 3.0, enemy_count: 1, objective: 'dps', tags: [], weight: 1.0 },
        clean));
    }
    markDirty();
    render();
    revalidate();
    toast(`added ${parsed.opponents.length} opponent(s) — set total_hp and check the live preview`);
  };

  return card;
}

/* ---------------------------------------------------------- arcana pane */

function renderArcanaPane(root) {
  titleBlock(root, 'Arcana Challenges',
    'Optional bonus fights unlocked after a specific act. They consume real vigor per ' +
    'attempt and grant nothing that feeds back into clearing the main ten acts, so within ' +
    'this simulator attempting one is pure cost.');

  const list = state.season.arcana || (state.season.arcana = []);
  list.forEach((arc, i) => {
    const card = el('div', 'card');
    const head = el('div', 'card-head');
    const nameIn = textInput(arc.name || '', (v) => { arc.name = v; markDirty(); renderSidebar(); revalidate(); });
    nameIn.className = 'input input-title';
    head.appendChild(nameIn);
    const del = el('button', 'btn btn-ghost btn-danger', '×');
    del.onclick = () => { list.splice(i, 1); markDirty(); renderSidebar(); render(); revalidate(); };
    head.appendChild(del);
    card.appendChild(head);

    const grid = el('div', 'grid-4');
    grid.appendChild(field('enemy level', numInput(arc.enemy_level, (v) => { arc.enemy_level = v; markDirty(); revalidate(); })));
    grid.appendChild(field('total HP (millions)', numInput(arc.total_hp, (v) => { arc.total_hp = v; markDirty(); revalidate(); }, 0.1)));
    grid.appendChild(field('enemy count', numInput(arc.enemy_count ?? 1, (v) => { arc.enemy_count = v; markDirty(); revalidate(); })));
    grid.appendChild(field('unlocks after act', numInput(arc.unlock_after_act, (v) => { arc.unlock_after_act = v; markDirty(); revalidate(); })));
    card.appendChild(grid);

    const objSel = el('select', 'input');
    for (const o of state.vocab.objectives) {
      const opt = el('option', null, o);
      opt.value = o;
      if ((arc.objective || 'survival') === o) opt.selected = true;
      objSel.appendChild(opt);
    }
    objSel.onchange = () => { arc.objective = objSel.value; markDirty(); revalidate(); };
    const objWrap = el('div', 'grid-4');
    objWrap.style.marginTop = '11px';
    objWrap.appendChild(field('objective', objSel));
    card.appendChild(objWrap);

    const tagWrap = el('div', 'taggroup');
    tagWrap.appendChild(el('div', 'taggroup-h', 'tags'));
    const tags = el('div', 'tags');
    for (const t of Object.keys(state.vocab.tags)) {
      const info = state.vocab.tags[t];
      const on = (arc.tags || []).includes(t);
      const chip = el('button', `chip ${info.kind}` + (on ? ' on' : ''), info.label);
      chip.title = `${t}\n\n${info.desc}`;
      chip.onclick = () => {
        arc.tags = on ? (arc.tags || []).filter((x) => x !== t) : (arc.tags || []).concat([t]);
        markDirty();
        render();
        revalidate();
      };
      tags.appendChild(chip);
    }
    tagWrap.appendChild(tags);
    card.appendChild(tagWrap);
    root.appendChild(card);
  });

  const add = el('button', 'btn', '+ add challenge');
  add.onclick = () => {
    list.push({ name: 'New challenge', enemy_level: 100, total_hp: 6.0,
                unlock_after_act: 3, objective: 'survival', tags: [] });
    markDirty();
    renderSidebar();
    render();
    revalidate();
  };
  root.appendChild(add);
}

/* --------------------------------------------------------------- widgets */

function field(label, control) {
  const l = el('label', 'field');
  l.appendChild(el('span', null, label));
  l.appendChild(control);
  return l;
}

function textInput(value, onInput) {
  const i = el('input', 'input');
  i.type = 'text';
  i.value = value ?? '';
  i.addEventListener('input', () => onInput(i.value));
  return i;
}

function numInput(value, onInput, step) {
  const i = el('input', 'input');
  i.type = 'number';
  if (step) i.step = String(step);
  i.value = value ?? '';
  i.addEventListener('input', () => onInput(num(i.value)));
  return i;
}

/* ------------------------------------------------------------ validation */

const revalidate = debounce(async () => {
  let r;
  try {
    r = await api('/api/validate', { season: state.season });
  } catch (err) {
    $('#footerSummary').textContent = 'validation failed: ' + (err.message || err);
    return;
  }
  const reactionsChanged = JSON.stringify(r.reactions) !== JSON.stringify(state.reactions);
  state.validation = r;
  state.reactions = r.reactions;
  renderIssues();
  renderSidebarBadges();
  if (reactionsChanged) render();
}, 260);

function renderIssues() {
  const { errors, warnings } = state.validation;
  const body = $('#footerBody');
  body.innerHTML = '';
  for (const e of errors) body.appendChild(issue('err', 'error', e));
  for (const w of warnings) body.appendChild(issue('warn', 'note', w));
  if (!errors.length && !warnings.length) {
    body.appendChild(el('div', 'issue', 'Nothing to report.'));
  }
  const s = $('#footerSummary');
  s.innerHTML = '';
  if (errors.length) {
    s.appendChild(el('span', 'bad-dot', '● '));
    s.appendChild(document.createTextNode(
      `${errors.length} error${errors.length > 1 ? 's' : ''} — saving is blocked`));
  } else {
    s.appendChild(el('span', 'ok-dot', '● '));
    s.appendChild(document.createTextNode('valid — safe to save'));
  }
  if (warnings.length) {
    s.appendChild(el('span', 'warn-dot', `   ● ${warnings.length} note${warnings.length > 1 ? 's' : ''}`));
  }
  $('#saveBtn').disabled = errors.length > 0;
}

function issue(cls, tag, text) {
  const d = el('div', 'issue ' + cls);
  d.appendChild(el('span', 'issue-tag', tag));
  d.appendChild(el('span', 'issue-body', text));
  return d;
}

function renderSidebarBadges() {
  const bad = new Set();
  for (const e of state.validation.errors) {
    const m = /^Act (\d+)/.exec(e);
    if (m) bad.add(Number(m[1]));
  }
  const items = $('#sidebar').querySelectorAll('.nav-item');
  for (const item of items) {
    const old = item.querySelector('.nav-bad');
    if (old) old.remove();
    const numText = item.querySelector('.nav-num').textContent;
    if (numText && bad.has(Number(numText))) item.appendChild(el('span', 'nav-bad', '●'));
  }
}

/* --------------------------------------------------------------- actions */

$('#footerToggle').onclick = () => $('#footer').classList.toggle('open');

$('#saveBtn').onclick = async () => {
  try {
    // Names are tidied once, here, rather than on every keystroke -- see
    // nameListCard for why filtering while the user is still typing corrupts
    // the mapping between inputs and array indices.
    for (const key of ['opening_characters', 'special_guests']) {
      const list = (state.season[key] || []).map((s) => (s || '').trim());
      state.season[key] = key === 'special_guests' ? list.filter(Boolean) : list;
    }
    const r = await api('/api/save', { season: state.season });
    if (!r.ok) {
      toast(`Not saved — ${r.errors.length} validation error(s). See the panel below.`, 'bad');
      $('#footer').classList.add('open');
      return;
    }
    state.dirty = false;
    $('#dirtyBadge').hidden = true;
    toast(`Saved ${r.path} (${r.bytes} bytes). Backup: ${r.backup || 'none needed'}`, 'good');
  } catch (err) {
    toast('Save failed: ' + (err.message || err), 'bad');
  }
};

$('#reloadBtn').onclick = async () => {
  if (state.dirty && !confirm('Discard unsaved changes and re-read the file?')) return;
  state.dirty = false;
  $('#dirtyBadge').hidden = true;
  await boot();
  toast('reloaded from disk');
};

$('#closeBtn').onclick = async () => {
  if (state.dirty && !confirm('You have unsaved changes. Close the editor anyway?')) return;
  try { await api('/api/quit'); } catch (e) { /* server is already going down */ }
  document.body.innerHTML =
    '<div style="display:grid;place-items:center;height:100vh;color:#8d95a8;font:14px system-ui">' +
    'Editor closed — control has returned to the terminal. You can close this tab.</div>';
};

window.addEventListener('beforeunload', (e) => {
  if (state.dirty) { e.preventDefault(); e.returnValue = ''; }
});

boot().catch((err) => {
  document.body.innerHTML =
    '<pre style="padding:28px;color:#f2748d;font:13px ui-monospace,monospace;white-space:pre-wrap">' +
    'Failed to start the editor:\n\n' + (err.stack || err.message || err) + '</pre>';
});
