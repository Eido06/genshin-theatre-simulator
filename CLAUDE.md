# Imaginarium Theatre Lunar Mode Simulator

Monte Carlo simulator that estimates the probability of clearing Genshin Impact's
Imaginarium Theatre on Lunar Mode with a given 28–32 character roster, and
produces diagnostics about which characters and acts are the bottlenecks.

This is a personal project. There is exactly one user, who plays the game and
maintains the season data by hand. Optimise for clarity and tunability, not for
generality, packaging, or a public API.

`docs/history.md` holds this project's round-by-round investigation history —
the narratives behind *why* the rules below are what they are, superseded
figures, and dead ends already tried. Read it when investigating why a rule
exists, or when suspecting a rule below has gone stale. This file is meant to
stay current-state only: new investigation narrative belongs in
`docs/history.md`, not here — only the resulting rule comes back to this file.

---

## What the program does

For each of N runs, it simulates one full Theatre attempt from Act 1 to Act 10:

1. Start with the 6 Opening Characters as the active cast, and a starting
   Fantasia Flower balance.
2. For each act: draw a weighted-random subset of candidate opponents from the
   act's pool, pick which one to fight (matchup-aware, not random -- this is
   what the game calls a "battle card," one per pool entry), pick 4 characters
   from the fieldable pool (vigor > 0), resolve the fight as a probabilistic
   win/loss, decrement vigor for everyone who fought.
3. On a win, earn more Fantasia Flowers, then run the **shop phase**: a panel
   of 4 event cards is drawn (recruit from the Alternate Cast, broadly or by
   element; a Wondrous Boon, including the 3 leveled reaction upgrades; a
   Mystery Cache), an `EconomyPolicy` picks at most one card (or rerolls the
   whole panel, with a limited run-wide budget), the pick is applied, and the
   panel redraws for another round -- repeating until the policy stops or
   can't afford/doesn't want anything left on offer.
4. A lost fight may be re-attempted up to `max_restarts` times; otherwise the
   run ends.

Aggregating across runs gives a clear rate, a failure histogram by act, which
teams won most often against each boss, and the single best run of the batch
(re-simulated deterministically for a full trace — see `SimulationOutput` in
`simulate.py`). Per-character marginal value is still (planned).

**The output that matters is not the headline clear rate.** It is the
comparative analytics — leave-one-out character value, build sensitivity,
failure histogram, best-team-per-boss. Those survive miscalibration of the
fight model because systematic bias mostly cancels between arms. The absolute
percentage is a rough gauge and should be described as such in any user-facing
output.

---

## Architecture

| File | Responsibility |
|---|---|
| `models.py` | Dataclasses (`Character`, `Opponent`, `Act`, `Season`, `SimConfig`, `ArcanaChallenge`, and the economy shapes: `EconomyConfig`, `EventSlot`, `BoonOption`, `MysteryOutcome`, `EconomyState`, `EconomyEvent`) + JSON loaders. No logic. |
| `engine.py` | Difficulty derivation, character/team power, elemental reaction tiers, fight resolution, `ScoreCache`. All balance constants live here. |
| `policies.py` | Pluggable `TeamPolicy`, `RecruitPolicy`, `OpponentPolicy`, `EconomyPolicy`, and `ArcanaPolicy` classes. |
| `economy.py` | Shop-phase mechanics: drawing event-card panels, resolving Mystery Cache outcomes, applying purchases. The `EconomyPolicy` decides *what* to buy; this module is *how* a purchase actually resolves — same split as `simulate.py`'s fight mechanics vs. `TeamPolicy`/`OpponentPolicy`. |
| `simulate.py` | The run loop, opponent-pool draw, vigor accounting, the shop phase, RNG discipline, traces (including the selection-legibility diagnostics -- fieldable pool, forced-vs-chosen, runner-up), boss-win aggregation, best-run selection. |
| `analytics.py` | Aggregation and report formatting: the summary report, per-boss winning-team frequency, the per-act economy log, and `format_traces`'s selection-legibility/score-decomposition blocks (`show_selection`/`show_score_explain`). No simulation logic. |
| `main.py` | Entry point. With no arguments (and a tty) it shows the launcher menu; with arguments it runs a batch headlessly, exactly as before. `--no-menu` forces the headless path. |
| `test_anchors.py` | Sanity anchors: the 4 aggregate clear-rate anchors (Invariant 6) plus a growing set of direct mechanism-level checks (e.g. `lunar_charge_gate_ok`, `quick_score_synergy_boost_ok`) for specific scoring rules that are easy to silently regress. Must pass after every change. |
| `data/season.json` | Season config (elements, opening cast, per-act opponent pools). Edited by hand or through the season editor (`python main.py` -> 1). Rebuilt from the game's own season-announcement page when a new season starts; numeric balance fields (`enemy_level`, `total_hp`, tags) are still hand-calibrated estimates, since the game doesn't publish the sim's internal units. |
| `data/roster.json` | **GENERATED, and written by the calculator ONLY** -- `tools/build_roster.py` from `data/characters.json`, whether run directly or through the character editor. The season-eligible subset, in the schema `engine.py` reads. Never hand-edit it and never write it from anywhere else: a file that can be both edited and regenerated loses the hand edits with no diff and no explanation. The generated-file header at the top of the file says so too. |
| `data/characters.json` | The **account**: every character owned, with artifacts, `kit_quality`, and kit-unlock state. Edited by hand or through the character editor (`python main.py` -> 2). The input side of the pipeline below. `"_"`-prefixed keys are comments and survive a load/save round trip (`OwnedCharacter.extra`) -- six characters carry one recording why their `kit_quality` or `archetype` is what it is. |
| `data/reference_season.json`, `data/reference_roster.json` | Frozen copies the clear-rate anchors run against -- see Invariant 6. Never edit these to track live data. |
| `ui/` | Edit-time only; nothing in the simulator imports it, same one-way rule as `tools/`. `launcher.py` (the menu); `season_schema.py` + `character_schema.py` (each editor's vocabulary, validation and serialisation -- server-free, so they're testable without a browser); `season_editor.py` + `character_editor.py` (JSON API wiring); `paste.py` (wiki paste parsing); `filesave.py` (back-up-then-atomic-write, shared by both editors); `webserver.py` (a ~150-line stdlib local HTTP harness); `static/` (both single-page front ends -- `season_editor.css` is the shared design system, `character_editor.css` adds only what the character editor needs on top). See "The launcher and the editors" below. |
| `tools/` | Edit-time only; nothing in the simulator imports it. `character_model.py` (the `characters.json` schema), `archetypes.py` + `strength.py` (the five derivations), `build_roster.py` (the pipeline), `import_good.py` (Genshin Optimizer), `validate_characters.py`, `compare_roster.py`, `migrate_roster.py`. Formulas documented in `docs/strength_model.md`. |

Run: `python main.py [n_runs] [greedy|threshold]`  (no arguments = launcher menu; `--no-menu` = headless)
Check: `python test_anchors.py`  (add `--skip-live` to drop the live-season report)
Rebuild the roster: `python -m tools.build_roster [--check|--explain NAME]`

### Data pipeline: the account, the season filter, and the fight model

```
data/characters.json   the ACCOUNT (artifacts, kit_quality, unlocks) -- hand-edited
        |  tools/import_good.py    <- Genshin Optimizer GOOD export (ARTIFACTS ONLY)
        |  tools/build_roster.py   validate -> season-filter -> derive
        v
data/roster.json       the SEASON-ELIGIBLE SUBSET
        v
engine.py / policies.py / simulate.py
```

Three rules hold this together, and breaking any of them defeats the point:

- **`engine.py` never imports `tools/` and never reads `characters.json`.** The
  calculator runs once per edit; the fight model runs millions of times per
  batch against the same five coarse fields it always did. See Invariant 7.
- **`build_roster` applies the season filter** (`element in season.elements` or
  a named special guest) and stamps `is_opening`/`is_special_guest` **from
  `season.json` on every build**. That is why those two flags are absent from
  `characters.json`: a stale season flag can't survive a season change if it is
  never stored in the first place. It fails loudly if the eligible count
  exceeds `season.max_cast`.
- **Only artifacts are imported from Genshin Optimizer.** The export's weapon
  and character blocks are bulk-defaulted -- 48 of 51 characters on starter
  white weapons, talents uniformly 9/9/9, levels uniformly 90, constellations
  uniformly 0, against a hand roster with Diona 60, Xingqiu C6, Fischl C6. So
  `weapon_quality`, `talent_avg`, `level` and `constellation` stay
  hand-maintained and `import_good` refuses to touch them. The newest
  characters (this season's most relevant ones) aren't in GO's database at all
  and keep their `unconverted` hand values -- manual entry is a permanent part
  of this pipeline, not a temporary gap. The character editor extends this by
  exactly one degree and no further: it can show what the export claims for
  those four fields and import them **per character, opted in, defaulted off**
  (`character_schema.IMPORT_OWNERSHIP`), so a real GO entry is usable without a
  re-import being able to flatten hand-entered investment. `weapon_quality` is
  still never imported at any setting -- it is a hand-calibrated scale GO has no
  equivalent of.

Both print a live in-place progress bar (`simulate._print_progress`, isatty-
gated so redirected/piped output stays clean) while a batch runs;
`simulate_many`'s optional `progress_label` names which scenario/seed is
currently running. Batches now run across worker processes by default (see
Invariant 1's parallelism note) -- each worker relays one progress update
per completed run through a single `multiprocessing.Manager` queue back to
the main process, which remains the only writer to stdout.

`analytics.summarize`'s act-10-outcome correlation uses
`RunResult.final_act_best_p` (the best achievable team's win probability at
the final act, via `team_policy.rank()`) rather than raw fieldable *count* --
WHO is left fieldable is what matters, not how many. `main.py` also runs
`simulate.compare_arcana_policies` -- a paired-CRN A/B between
`VigorAwareArcanaPolicy` and `NeverArcanaPolicy` -- at a smaller N than the
main batch (two extra full batches on top of the main one is expensive), and
prints the result after the main report.

### The launcher and the editors

`python main.py` with no arguments (and a tty) shows a three-option menu:
1) edit the season, 2) edit the characters, 3) run the simulation -- which is
the **default**, so a bare Enter reaches it in one keystroke. With arguments,
or with `--no-menu`, or when stdin is not a tty, it runs headlessly exactly as
it always did -- roadmap items 10 and 11 drive many unattended batches, so a
scriptable entry point is not optional. `main.py`'s simulator imports moved
inside `run_simulation()` and `ui` is imported inside the menu branch, so the
menu appears instantly and a headless run never pays for the UI stack.

**The season editor is a local browser UI over `data/season.json`,** served by
`ui/webserver.py` on `127.0.0.1` at an ephemeral port. **Stdlib `http.server`,
not Flask** -- this project has zero third-party dependencies, and taking one so
a personal tool can serve six JSON endpoints would mean a fresh checkout fails
with `ImportError` before it can show a menu the user may never open. The server
refuses non-loopback clients *and* non-localhost `Host` headers (a page in the
user's own browser can be pointed at 127.0.0.1; this server writes files), and
exits when the page closes so nothing lingers. The front end is plain
HTML/CSS/JS with no build step and no CDN.

**Every rule lives in `ui/season_schema.py`, which is server-free** -- plain
functions over plain dicts. That is what lets `test_anchors.py` check the
editor's claims without a browser. `season_editor.py` is only wiring.

**The editor never reimplements engine math, and this is load-bearing.**
Derived difficulty goes straight to `engine.act_requirements`; the live roster
preview goes through `ScoreCache` + `GreedyTeamPolicy.rank`. The whole point of
the preview is to give `enemy_level`/`total_hp` the calibration feedback loop
they have never had, so a second copy of the DEF formula in the UI would have
the user hand-calibrating against a number no simulation consumes -- while
looking entirely correct. Pinned by `test_anchors.season_editor_derive_matches_engine_ok`.
The preview is explicitly an **upper bound**: every character is fieldable and
no boons are bought, so it answers "can this roster beat this act at its best",
not "will a run beat it". It builds a fresh `ScoreCache` per request, because
`ScoreCache._base` keys on `id(opponent)` and a per-request `Opponent` gets
garbage collected.

**Three things the editor is deliberately loud about**, all for the same
reason -- a silently wrong season file produces a silently wrong simulation,
which is worse than a crash because the user calibrates these numbers by hand:

- **Tags are classified, not listed.** `OPPONENT_TAGS` marks each tag as
  difficulty / soft / hard / matchup / **inert**, and inert ones (currently
  `single_target`) say "recorded but not modelled, changes no simulated
  outcome" rather than sitting next to the live ones looking identical.
  `season_editor_tag_catalogue_ok` checks both directions against the engine.
- **Reactions are a two-level control**, off / helps / required, mapping to the
  soft tag and the hard tag. Where the engine has no tag for a half, that
  button is disabled with the reason rather than writing nothing silently
  (Electro-Charged has no hard form, Lunar-Charged and Overload have no soft
  form). Rows are drawn for every reaction the engine has a tag for, not just
  the season's own three, because a hard gate can name an off-season reaction
  only a special guest can produce -- `requires_overload` works this season
  solely because Arlecchino and Chevreuse are pyro guests. A season reaction
  pair with **no** engine tag gets a disabled row explaining that no act can
  ask for it; on the current season that is Superconduct/Stellar-Conduct, which
  makes the open question about a `wants_stellar_conduct` tag visible in the UI
  instead of only in this file.
- **Pasting from the wiki reports rather than guesses.** `ui/paste.py` scans
  levels/counts/HP tolerantly and shows a per-line table of what it recognised
  and what it did not. Critically, it refuses to invent `total_hp`: the wiki
  publishes per-enemy HP at a level or nothing at all, while `Opponent.total_hp`
  is summed wave HP in millions -- a unit the game has never published, which is
  why it is a hand-calibrated estimate. A paste with no HP leaves the field
  alone and says why.

**Changing the season's elements warns, never blocks.** The validation pass
covers which three Brilliant Blessing reactions now exist, roster characters now
off-element (with the reminder to re-run `build_roster`), opening characters
missing or off-element, roster tags gone inert (`cryo_res_shred` without cryo,
`lunar_charge`/`lunar_charge_enabler` without hydro+electro), acts requiring a
reaction the *eligible* roster cannot field -- computed against season elements
**plus special guests**, since that distinction is exactly what makes
`requires_overload` satisfiable -- acts carrying `wants_lunar_charged` with no
converter-plus-backup available, and whether `apply_blessing_state`'s
hydro-electro Lunar-Charged exemption has become dead code.

**Two bugs the editor's first real use turned up (2026-09-06), both worth not
re-introducing:**

- **A control whose `commit` REPLACES a container must re-read that container at
  commit time.** `nameListCard` captured the names array by value at render
  time while `commit` replaced `state.season.opening_characters` wholesale, so
  every input rebuilt from the same stale snapshot and only the last field
  edited survived -- typing a fresh six-name cast saved one name and silently
  dropped five. It now takes a `read()` function. Relatedly, it no longer
  filters empty entries per keystroke (that re-indexed the inputs after any
  cleared field); empties are stripped once, on save.
- **Verify a byte copy by comparing bytes, never decoded text.** `save()`'s
  backup used `read_text`/`write_text`, and Windows text mode turned every
  `
` into `

`, so a backup came back one byte per line larger than the
  file it was backing up. `season_editor_roundtrip_ok` checked this and passed
  anyway, because `read_text()` translated the CRLF straight back on the way
  in. Both the copy and the check are now byte-level.

**Saving is back-up-then-atomic.** A timestamped copy goes to a `backups/`
folder *beside the file being saved* (so `data/backups/` in the normal flow --
derived from the path, not a fixed constant, so a sandbox or alternate-location
save doesn't drop its backups into the repo) before anything is written; the write itself is a temp file in the same
directory followed by `os.replace`, so an interrupted save cannot truncate an
irreplaceable hand-maintained file; and `save()` re-loads what it just wrote.
Validation errors block a save, warnings never do.

The writer drops keys whose value equals the loader's default (same trick
`build_roster` uses for `roster.json`) and preserves the hand-written layout --
one line per opponent, inline element arrays -- rather than `json.dumps(indent=2)`,
which grew the file ~40%. **The droppable-defaults table is read off the
dataclasses, not hand-listed**: a hand-listed one had `special_guests: []` in
it, and `Season.special_guests` is a *required* field, so a season with no
guests would have been written in a form `load_season` cannot read.
`season_editor_roundtrip_ok` caught that; keep it derived.

Old flat single-enemy acts (still accepted by `models._parse_act`) are
normalised to the equivalent 1-entry pool on load, and the UI says so -- a
formatting change, not a semantic one.

**The season editor only ever writes `data/season.json`, and the character
editor only ever writes `data/characters.json` + `data/roster.json`.** Neither
touches `data/reference_season.json` or `data/reference_roster.json`, so
Invariant 6 is unaffected by any edit made through either -- which is precisely
why task G had to land first.

**The character editor is a local browser UI over `data/characters.json`**
(`python main.py` -> 2), added 2026-09-06 (Task I). Same stack, deliberately:
`ui/webserver.py` is editor-agnostic (hand it a static dir and a routes dict),
the front end links `season_editor.css` as the shared design system, and every
rule lives in the server-free `ui/character_schema.py` exactly as the season
editor's live in `season_schema.py`. `character_editor.py` is only wiring.
`ui/filesave.py` holds the back-up-then-atomic-write primitives both editors
use, so the byte-copy lesson below is written down in one place.

**Saving computes strength; the simulation never does.** That was the explicit
requirement, and it decides the save order, which is load-bearing: back up both
files, write `characters.json` atomically, **re-read it from disk**, run the
real `tools/build_roster.py` pipeline, write `roster.json` atomically. Never the
other order, and never from the in-memory document -- what lands in
`roster.json` is then provably derived from what landed in `characters.json`,
and no code path exists by which the editor could write a roster entry itself.
Every save reports which characters' derived fields moved and by how much
(`character_schema.roster_diff`), because a silent regeneration of the file the
simulator depends on is exactly what produces an unexplained clear-rate shift
three sessions later.

**The derivation is shown, and checked against the engine rather than
re-derived.** `char_offense`/`char_sustain` have no `explain` hook and
`engine.py` was out of scope for this task, so `character_schema._offense_terms`
assembles the factor list from engine's own constants and
`_constellation_multiplier` -- and then the product is compared against
`engine.char_offense`/`char_sustain` on every request, with a loud banner in the
UI if they disagree. Same rule the season editor follows, enforced differently
because the shape of the code allowed it differently. Pinned by
`test_anchors.character_editor_derive_matches_engine_ok`. The five coarse fields
themselves come from `tools.strength.derive` and
`tools.build_roster.build_character` (a public alias for `_build_character`,
added for this) -- never a second copy.

**The GO import merge is an explicit ownership table, not a convention.**
`character_schema.IMPORT_OWNERSHIP` lists every field group, who owns it, and
whether it is imported by default; the UI renders it verbatim next to the diff.
Artifacts are GO-owned and on by default. Level, constellation, talents and
weapon are offered **per character but default OFF**, because Task G established
against the real export that GO's character block is bulk-defaulted (see the
pipeline note above) -- so the fields stay representable without a re-import
being able to silently flatten hand-entered investment. Everything else
(`kit_quality`, `archetype`, `role`, `preferred_sets`, `nonartifact_crit`/`er`,
`kit_unlocks`, `tags`, `buff_elements`, the ownership flags, `unconverted`, and
`weapon_quality` specifically) is never written by any import path at any
setting; the weapon group updates name/refinement/level *in place* rather than
replacing the object, which is what keeps `weapon_quality` alive. Accepting the
talents group also clears `talent_avg_override`, since leaving both would keep
silently using the migrated fractional average. `plan_import` shows a diff;
`apply_import` recomputes that plan server-side and applies only the ticked
groups, so no value makes a round trip through the browser. Pinned by
`test_anchors.character_editor_import_merge_ok`.

**The three views**, in the order the user works in them: a sortable *roster
overview* (every character, the five fields the simulator consumes, `offense`/
`sustain`, flags -- all computed per request, never read back from
`roster.json`, so the table cannot show a stale number); a *character detail*
view whose derivation panel recomputes on every keystroke; and an *import* view.
Deliberately NOT built, per the task's own scope: character comparison, team
planning, optimisation. This is a data editor; team selection is the simulator's
job and roadmap item 7's territory.

**What the editor is loud about**, same spirit as the season editor's three:

- **Character tags are classified, not listed.** `CHARACTER_TAGS` marks each as
  live / inert / derived, and `hexerei` is `derived` -- emitted by
  `build_roster` from `kit_unlocks`, not hand-set. Hand-writing it into `tags`
  while the unlock is unticked *would* fire the engine's team gate on an account
  that has not done the quest, so that combination is a specific warning.
  `character_editor_tag_catalogue_ok` checks the catalogue against
  `tools/validate_characters.py`'s authoritative live/inert split in both
  directions.
- **`er_ok: FALSE` is shown as a flag, not a number.** It multiplies offense by
  a flat `ER_FAIL_OFFENSE_MULT` (Invariant 7's breakpoint), which is far too
  large an effect to discover later in a trace. So is "not derivable": leaving
  `nonartifact_er` at exactly `1.0` means *not supplied*, and the UI says so
  rather than showing a confident wrong answer.
- **A raw `build_rv` outside the 0.3-1.3 clip is reported as a probable wrong
  archetype**, not as extraordinary artifacts -- which is what it almost always
  actually means.

**Validation:** everything `tools/validate_characters.py` already checks (it is
called, never reimplemented), plus the season-scoped questions only the editor
can ask -- roster size against both `min_cast` and `max_cast`, per-element
coverage, opening-cast ownership with the trial-build reminder, tags gone inert
this season (via `season_schema.TAG_SEASON_REQUIREMENTS`, now shared so the two
editors cannot reach different conclusions), `needs_healer` with no eligible
healer, partial artifact sets, and whether Lunar-Charged is activatable at all.
Errors block a save; warnings never do -- this is the user's own account data.

**Round-tripping `characters.json` is lossless, and that had to be fixed
first.** `OwnedCharacter.from_json` used to strip every `"_"`-prefixed key and
had no way to emit one again; six characters carry a `_comment` recording why
their `kit_quality` or `archetype` is what it is, and the first save from an
editor would have deleted all six silently. `OwnedCharacter.extra` now carries
unknown and comment keys through, emitted before the known keys (where they sit
in the real file), so the round trip is byte-stable rather than merely semantic.
**Generalise: an editor's first job is to prove it can open and re-save a file
without changing it -- check that before building anything on top.**

### Data model: an act is a slot, not a fixed fight

`Act` no longer carries enemy stats directly — it holds `opponents: list[Opponent]`,
a weighted pool. `simulate.draw_opponents` samples `cfg.opponent_choices`
candidates from that pool per attempt (weighted, without replacement); an
`OpponentPolicy` then picks which one actually gets fought. `Opponent` carries
everything `engine.py` needs to score a fight (`enemy_level`, `total_hp`,
`enemy_count`, `objective`, `tags`, `weight`). Old flat-schema act JSON (single
enemy inline) still loads fine — `models._parse_act` wraps it as a 1-entry pool.

### Data model: scoring is split into a cacheable baseline + run-scoped state

`engine.team_scores(team, opponent, cfg) -> (offense, sustain, elements_present)`
is pure and depends only on builds/opponent — this is what `ScoreCache`
memoises. Blessing Level and reaction-upgrade levels change *during* a run (the
whole point of the shop phase), so they're applied afterwards by
`apply_blessing_state`, a cheap scalar-multiplier pass, and tracked as ambient
state on the cache via `ScoreCache.set_blessing_state(...)`, called once per
act before anything else touches that act. `ScoreCache.evaluate(...)` also
accepts explicit `blessing_level`/`reaction_levels` overrides for one-off
hypothetical lookups without mutating the shared ambient state — this is what
lets `LookaheadEconomyPolicy` ask "what if I buy this boon" cheaply. See
Invariant 5.

`team_scores`/`apply_blessing_state` also accept an optional `explain: list[str] | None`
that, when given a list, appends a human-readable line after every step that
changes offense or sustain -- purely observational, never read back into the
computation, so it can't change the returned numbers. This is the exact same
function and branches either way, not a forked copy of the math.
`ScoreCache.explain(team, opponent, ...)` wraps both calls and returns the
full decomposition alongside the usual `(p, stella, off_ratio, sus_ratio)`;
it recomputes outside `self._cache` (rather than reusing a cache hit) so the
log is always fully populated. Not on the hot path -- only call it for a
handful of traced acts, not the full run batch. This is what
`format_traces(..., show_score_explain=True)` and the selection-legibility
diagnostics below are built on.

---

## Invariants — do not break these

These were decided deliberately during design. If a change appears to require
violating one, stop and raise it rather than working around it.

### 1. Common random numbers (CRN)

Run `i` draws exclusively from `random.Random(cfg.base_seed + i)`. Two different
configurations compared at the same run index must see the same recruitment
offers and the same fight rolls.

This means **RNG must be consumed in a stable order**. Do not add, remove, or
reorder RNG draws inside the run loop without considering that it desynchronises
every comparison. Iteration over collections that feed `rng.sample` must be
deterministically ordered (this is why `unrecruited` is sorted by name).

The shop phase is now the largest RNG-consuming block per act: each round of
the break draws a fresh panel of `event_slots_per_break` cards (fixed
left-to-right order before any policy decision, mirroring
`draw_opponents`'s "draw first, decide after" pattern), the policy picks one
(consuming further RNG resolving a Mystery Cache, if that's the pick), and
the whole panel redraws for another round -- so a single break can consume
many rounds' worth of draws now, not a fixed one-pass-per-slot amount. Two
policy arms that make *different* decisions at the same run index (e.g. one
rerolls or keeps shopping longer, the other doesn't) will consume different
amounts of downstream RNG from that point on — this was already true of the
restart loop and differing recruit choices before the shop phase existed;
it's a bigger surface now, not a new risk.

CRN exists because leave-one-out analysis produces ~30 comparisons; without
paired sampling, several characters show a 3-point "effect" that is pure noise,
and ranking floats exactly those to the top. It's also what makes best-run
tracking cheap: `simulate_many` re-simulates only the winning `run_index` with
`keep_trace=True` to recover its full trace, instead of tracing every run.

**Process parallelism is an exact transformation under CRN, not an
approximation.** `simulate_many`'s `n_workers` param (default: auto-detect
via `os.cpu_count()`, above `MIN_RUNS_FOR_PARALLEL`; pass `1` to force the
old serial loop) splits a batch into contiguous per-`run_index` chunks
(`simulate._chunk_ranges`/`_run_chunk`), each handled by its own worker
process with its own fresh `ScoreCache`/`LookaheadEconomyPolicy` instance --
since every run already draws from an independent `random.Random(base_seed
+ run_index)`, *which process* executes a given run_index cannot change its
result. Results are always reassembled in `run_index` order before
`best_run`/`representative_run` selection or `boss_stats` aggregation, so
output is deterministic regardless of completion order.
`test_anchors.parallel_determinism_ok` verifies this directly (same
`base_seed`, `n_workers=1` vs `n_workers=4`, every `RunResult` field plus
`boss_stats` compared) and is a permanent anchor, not a one-off check --
see its docstring for why: it's exactly the check that caught a real,
pre-existing (not parallelism-caused) bug, `team_scores`'s `carry_element`
being order-dependent for any team with 2+ `dps`-role characters (fixed
2026-08-09; see `docs/history.md`). Each worker's caches are cold and
independent -- no cross-process cache sharing, so per-worker hit rates and
memory are each smaller than the single shared-cache serial batch would
show, a real (documented) cost/benefit tradeoff, not a correctness concern.
`_paired_batch` (backing `compare_arcana_policies`/
`compare_opponent_policies`) reuses the same parallel driver.

### 2. Balance constants live in exactly two places

- `SimConfig` in `models.py` — run-level knobs the user tunes per experiment.
  `EconomyConfig` (Fantasia Flower costs/income, event weights, mystery-outcome
  tables, reaction-upgrade levels) nests inside `SimConfig.economy` rather than
  becoming a third top-level config, keeping ~20 new knobs organised without
  adding a new location.
- The `TUNING` block at the top of `engine.py` — scale calibration.

No magic numbers about game balance anywhere else. Two established exceptions:

- **Policy decision-heuristic tuning** (how a policy weighs its own options,
  not game balance itself) — e.g. `GreedyTeamPolicy.EPS`,
  `CANDIDATE_POOL`/`QUICK_SCORE_SYNERGY_BOOST`, `LookaheadEconomyPolicy`'s
  `VIGOR_CRISIS_VALUE`/`MIN_BUY_VALUE`/`LOOKAHEAD_ACTS`/etc. — lives as
  module-level constants in `policies.py` next to the policy that uses it.
- **Diagnostic-only labeling thresholds** that classify trace output but
  never influence a simulated outcome — e.g. `simulate.FORCED_TEAM_THRESHOLD`
  (when a trace entry gets marked `forced` vs `chosen`) — live as module-level
  constants next to the code that computes the label, clearly commented as
  non-balance.

If a policy or the run loop needs a *balance* number, add it to one of the
two real places (`SimConfig`/`EconomyConfig` or the `TUNING` block) and
import it -- don't add a third.

### 3. Difficulty is two scalars, never one

Every opponent has an **offense requirement** and a **survival requirement**.
Collapsing them loses the distinction between a DPS check and a survival stage.
For `objective == "survival"` fights, offense still matters (a team that can't
kill anything can't shorten the fight) but is capped to a soft floor/ceiling
band (`SURVIVAL_OFFENSE_FLOOR`/`SURVIVAL_OFFENSE_FULL_AT` in `engine.py`) rather
than gating the outcome outright.

Offense requirement uses the real DEF formula:
`(char_level + 100) / ((char_level + 100) + (enemy_level + 100))`.

`engine._resolve_probability`/`ScoreCache.evaluate`/`win_probability` return a
5th value, `off_credit` (the capped multiplier actually applied to a survival
fight's ratio; `None` outside a survival fight, where `off_ratio` itself is
used uncapped) specifically so trace output can show what was actually used.
Before round 5 (2026-08-10), `format_traces` printed the bare, uncapped
`off_ratio` on every fight including survival ones, so a high-offense/
low-`p` survival line (a *correct*, expected outcome under this Invariant)
reliably read as a scoring bug. It now prints `off=X->cap(Y)` on a survival
fight instead of the bare ratio.

### 4. Policies are objects, not inline logic

Team selection, recruitment, opponent choice, and now how to spend Fantasia
Flowers between acts are all pluggable. Never hardcode a strategy into
`simulate_run` or `economy.run_shop_phase`. Comparing policies is a
first-class output of the project — "how should I play this?" is one of the
questions the tool answers.

- `BestOddsOpponentPolicy` (default): scouts every presented opponent option
  with the team policy and fights whichever the currently available roster
  beats most reliably; `RandomOpponentPolicy` is the no-scouting baseline used
  to verify scouting actually helps (`test_anchors.py`).
- `GreedyTeamPolicy` (default `TeamPolicy`): its combinatorial search
  (`rank()`) returns every candidate team it evaluated, best `p` first;
  `select()` is a thin wrapper that takes the top of that list (within `EPS`,
  cost-tiebroken). Diagnostics reuse `rank()` directly to recover the
  runner-up team without a second, forked search implementation.
- `ThresholdTeamPolicy`: fields the *cheapest* team among those clearing
  `bar + SAFETY_MARGIN`, not the highest-`p` one. Also exposes `rank()`, same
  contract as `GreedyTeamPolicy`, for the same diagnostics reuse. "Cheapest"
  is not just raw `char_offense`+`char_sustain` (see `_team_cost` in
  `policies.py`) -- it also adds an opportunity-cost premium for spending a
  character who's one of the few fieldable answers to an upcoming hard
  reaction gate (`requires_freeze`/`requires_overload`/`wants_lunar_charged`),
  highest when they're the only remaining way to satisfy that gate
  (`GATE_SCARCITY_BOTTLENECK_COST`), smaller when a redundant backup exists
  (`GATE_SCARCITY_BACKUP_COST`). `remaining_acts` (the season acts after the
  current one) is threaded through `TeamPolicy.select`/`OpponentPolicy.choose`
  to make this possible; it's optional and defaults to no scarcity term, so
  the economy policy's hypothetical "what if I recruit X" evaluations (which
  have no season context at that call site) are unaffected. See
  `docs/history.md` for why both the cost-minimization rule and the scarcity
  premium were added — each fixed a specific observed bad selection.
- `LookaheadEconomyPolicy` (default `EconomyPolicy`): prices every candidate
  purchase by its estimated marginal win-probability contribution over the
  next `LOOKAHEAD_ACTS` acts, using the exact same `cache.evaluate` machinery
  the run loop resolves fights with, plus a vigor-deficit override (see
  Invariant 5) that dominates the priority ordering when the roster's
  remaining vigor can't cover what's left of the season. The shop panel is a
  pick-one, so purchase choice is a simple argmax over the (at most) 4 cards
  on offer, filtered to what's affordable; a panel where nothing clears the
  buy bar triggers a reroll instead of a purchase whenever a reroll charge
  remains (see the boon/reroll note under "Known open questions").
- `VigorAwareArcanaPolicy` (default `ArcanaPolicy`): decides whether to spend
  vigor on an optional Lunar Arcana attempt this act-break -- see the "Arcana
  Challenges" bullet under "Game mechanics being modelled".

### 5. Blessing Level is dynamic, and vigor supply is a hard economy constraint

Team power takes current Blessing Level and reaction-upgrade levels as
arguments (see the "cacheable baseline + run-scoped state" data-model note
above). Blessing Level has two components: a **static** one from account
roster size (`blessing_per_extra_roster_slot` per character owned above
`season.min_cast` — this is the same thing the old `blessing_flat_per_extra`
mechanic modelled, just expressed through the level formula now) and a
**dynamic** one that grows as boons get bought during the run
(`blessing_per_boon` per Wondrous Boon or reaction upgrade). Recruiting a
character *into the active team* moves neither number — it doesn't change how
many characters the account owns.

Separately, but for the same underlying reason (the shop phase is a
policy-gated, flower-costed recruit source, not an unconditional free recruit
loop): **the season needs roughly 40–52+ vigor-uses against 12 starting (6
openers × 2 vigor), so the shop's recruit supply and the economy policy's
prioritization must reliably close that gap.** The base 40 is the 10 main
acts (4 slots each); Arcana Challenges add a variable amount on top --
they cost real vigor per attempt (not free/unlimited), 4 per attempt,
re-attemptable at a later act-break up to `cfg.arcana_max_restarts` (2,
default) more times, so up to 4 × (1 + arcana_max_restarts) = 12 vigor per
challenge in the worst case, times however many challenges the season has
(currently 2) -- 40 base + up to 24 from arcana = up to roughly 64, though
most runs won't need every challenge's full retry budget. If future changes
touch the economy's recruit supply, the policy's vigor logic, or arcana's
retry budget, re-run the anchors — a whale roster failing near-total is the
tell that this regressed (see `docs/history.md` for the incident that first
surfaced this constraint).

**A vigor-point deficit is not the only way the economy can fail the
endgame, and body count is the wrong crisis metric for the other way.**
`VIGOR_CRISIS_VALUE` catches a roster that's running low on total
vigor-uses; it can't catch a roster that has plenty of vigor-uses spread
across bodies that don't add up to a viable final-act team (wrong elements,
too many redundant supports, the wrong reaction online) — a real,
independently observed failure mode: a 2000-run batch had 8 fieldable
characters and a genuinely unwinnable final-act matchup at the same time
(`docs/history.md`'s 2026-08-10 "blind to the only act that decides runs"
entry). `analytics.summarize`'s act-10 correlation already told you which
metric actually predicts the outcome: `best_team_p` (r≈+0.6, via
`team_policy.rank()`) dominates `blessing_level` (r≈+0.1) — WHO is left
fieldable, not how much vigor is left or how many bodies hold it.

`policies.projected_final_act_p(fieldable, remaining_acts, team_policy,
cache, blessing_level=None, reaction_levels=None)` is the shared,
callable-mid-run version of that same question: the best achievable team's
win probability at the season's *literal* final act (`_final_act_opponent`
— the act with the highest `.index` among what's left, **not** the general
`_lookahead_opponents` window, which boss-prioritizes and truncates to
`LOOKAHEAD_ACTS` and can push the actual final act out of view whenever a
season has more boss acts than the window — this season's 4 happen to
exactly fill `LOOKAHEAD_ACTS=4`, which is a coincidence of the current data,
not a guarantee). Two call sites:

- `LookaheadEconomyPolicy.plan()` prices every recruit and boon candidate by
  how much it moves this specific, undiluted probability, weighted by
  proximity to the end (`FINAL_ACT_WEIGHT * final_proximity * Δp`, added
  *alongside* the existing per-act-averaged `LOOKAHEAD_ACTS` term and the
  vigor-deficit override, never replacing either). `final_proximity` — a
  `min(1, FINAL_ACT_PROXIMITY_ACTS / n_remaining)` ramp — is deliberately 0
  more than `FINAL_ACT_PROXIMITY_ACTS` acts out: this early, the projection
  is measured against the *currently* fieldable roster, which hasn't been
  vigor-depleted by the acts in between yet and reads artificially strong,
  so the term is skipped entirely (no search, no contribution) rather than
  acted on. The undiluted part matters as much as the proximity weighting —
  the general `LOOKAHEAD_ACTS` term divides by `len(opponents)`, which
  buries a candidate whose whole benefit is "saves the one fight that
  decides the run" under near-zero deltas on the other, already-comfortable
  lookahead opponents. Both the recruit and boon variants reuse
  `LookaheadEconomyPolicy`'s existing incremental search machinery
  (`_base_teams_and_p`/`rank_extended`) rather than a fresh combinatorial
  search — when the final act is already part of the general lookahead
  window (true all season here), its baseline is read directly off the
  already-computed `base_teams`/`base_p` instead of paying for a second
  search.
- `VigorAwareArcanaPolicy.decide()` adds one more gate, alongside its
  existing vigor-margin/fieldable-buffer checks, not replacing them: decline
  whenever fielding this specific challenge team would drop
  `projected_final_act_p` by more than `FINAL_ACT_ARCANA_MAX_DROP`. This is
  the direct answer to the question the arcana investigation
  (`docs/history.md`, 2026-08-10) left open — "will spending 4 vigor here
  hurt me later" is unanswerable from a body count and answerable from
  projected final-act strength.

Measured effect (2000-run matched-seed batch, `base_seed=1234`, production
policy stack, before vs. after this term): act-10 failures 398→351 (92.6%→
89.8% of all failures), clear rate 78.5%→80.5%, `final_act_best_p` median
0.645→0.717 (mean 0.604→0.633, fraction below 0.5 40.4%→36.1%) — the
distribution shifted up as intended, it didn't just move the pass/fail line.
`final_flowers` at run end went *down* (mean 62.7→52.3, median 40→30), not
up, ruling out the failure mode where a stricter bar just makes the policy
hoard because nothing clears it. Cost: 91.2ms/run→103.1ms/run parallel
(+13.1%), inside the ~20% budget this change was scoped to. Constants
(`FINAL_ACT_PROXIMITY_ACTS`, `FINAL_ACT_WEIGHT`, `FINAL_ACT_ARCANA_MAX_DROP`)
live in `policies.py` per Invariant 2's policy-heuristic exception — a
policy-decision tuning knob, not game balance. Full before/after detail in
`docs/history.md`'s 2026-08-10 entry.

This does **not** fix every act-10 loss — confirmed by re-tracing the exact
run this task's evidence was drawn from: its late-game recruit offers had a
provably zero marginal contribution to the final-act matchup even under an
unpruned, un-truncated search (not a candidate-pool artifact), because by
then every strong roster member was already vigor-exhausted on earlier,
comfortably-won acts. Recruiting can only decide *whether* a body is in the
active roster, not *which* four of them a myopic, no-lookahead
`TeamPolicy`/`RecruitPolicy` spends on which act — that's Roadmap item 7
(lookahead team/recruit policy), deliberately out of scope here per this
task's own scope warning. Some fraction of act-10 failures are downstream of
that fielding-choice gap and will only close when item 7 lands.

### 6. The sanity anchors are the spec

`test_anchors.py` asserts: a maxed roster clears >98%, a deliberately weak
roster clears <2%, the realistic roster falls between them, and scouting the
opponent pool (`BestOddsOpponentPolicy`) never does worse than not scouting
(`RandomOpponentPolicy`). If a change breaks an anchor, the model is wrong —
fix the model, not the test. Anchors may only be loosened with explicit
discussion.

**The clear-rate anchors run against a FROZEN season and roster
(`data/reference_season.json` + `data/reference_roster.json`), never the live
files (added 2026-09-06, Task G).** A spec has to hold something still. Once
`tools/build_roster.py` regenerates `data/roster.json` in one command and a
season editor rewrites `data/season.json` in another, an anchor bound to those
files stops measuring the model at all — it measures whatever season is
currently being played with whatever characters are currently owned, and
there is no way left to tell a real model regression from "this season is
harder" or "I pulled different characters." **Never repoint the anchors at the
live files, and never edit a reference file to reflect live data.** If a new
season genuinely needs to become the reference (e.g. the old one stops
exercising a mechanism), that is a deliberate re-baselining: replace the file,
re-measure every anchor, and record the before/after numbers with their N.

The live files are still exercised, by `test_anchors.live_season_report()` —
deliberately a **report, not an anchor**, printed after the pass/fail block and
free to move. It runs at the same N and the same policy stack as the realistic
anchor so the two print side by side and are directly comparable. `main.py` is
not a substitute: it defaults to `ThresholdTeamPolicy(0.85)` where the anchors
use `GreedyTeamPolicy`, so its number answers a different question.

Two Task-G additions to the mechanism anchors, both cheap:
`calculator_deterministic_ok` (building the roster three times from the same
`characters.json` must produce byte-identical output — that file feeds a
CRN-based simulator, and a wobbling input would desynchronise every paired
comparison for a reason nobody would think to look for) and
`roster_order_independent_ok` (character order in `roster.json` must not change
any result — `build_roster` emits name-sorted, which is *not* the order the
hand-written file used, so this stopped being a free assumption).

Three Task-H additions, also cheap (no simulation), all guarding one failure
mode — the season editor telling the user something the simulator doesn't do:
`season_editor_derive_matches_engine_ok` (the difficulty the editor SHOWS must
equal `engine.act_requirements` bit for bit, checked over every opponent and
arcana in both seasons, synthetic corners for each branch, and again through
the dict-of-strings path a browser form posts — the editor exists to give
`enemy_level`/`total_hp` a calibration loop, so a second copy of the DEF
formula there would have the user calibrating against a number nothing
consumes, while looking correct), `season_editor_tag_catalogue_ok` (checks the
editor's tag catalogue against the engine in *both* directions by adding each
tag to a probe opponent: a tag offered as live must move a real number, a tag
labelled "not modelled" must move none, and the catalogue's hard-gate set must
equal `ALL_HARD_GATE_TAGS`), and `season_editor_roundtrip_ok` (open + save
unchanged must leave `load_season`'s result semantically identical, the old
flat act form must still survive, and the backup must match the pre-save
bytes). That last one caught a real bug in its own feature on the first run —
see "The launcher and the editors" on why the droppable-defaults table must
stay derived from the dataclasses.

Four Task-I additions, same shape and also simulation-free, for the character
editor: `character_editor_roundtrip_ok` (open + save unchanged must leave
`characters.json` **byte**-identical — hand `_comment` keys included — must
leave `roster.json` byte-identical to what `tools/build_roster.py` produces
from the same input, and must back both up first, verified as bytes),
`character_editor_derive_matches_engine_ok` (the strength decomposition the
editor SHOWS must multiply out to `engine.char_offense`/`char_sustain` exactly,
over every real character in both seasons plus synthetic corners for the
branches a real roster may not currently contain — a failed ER breakpoint, both
constellation tables, a healer, a low-level shielder),
`character_editor_tag_catalogue_ok` (the editor's character-tag catalogue
against `tools/validate_characters.py`'s live/inert split in both directions,
plus that `hexerei` is still classified as calculator-emitted rather than
hand-set), and `character_editor_import_merge_ok` (a GO re-import updates
artifacts in place, never duplicates a character, is idempotent, and touches no
hand-entered field — including `weapon_quality` even when every optional group
is opted into). That last one is the destructive-failure anchor of the set: it
guards the only operation in this project that can silently overwrite judgement
calls nothing can re-derive.

**All four run against the LIVE `data/characters.json`, deliberately, and that
is not a violation of the frozen-reference rule above.** They assert nothing
about clear rates — they check file handling, arithmetic agreement and merge
behaviour, all of which must hold for whatever account data actually exists.
There is no `reference_characters.json` and there should not be one; the
clear-rate anchors' frozen reference is what holds the *spec* still.

Beyond those 4 aggregate clear-rate anchors, `test_anchors.py` also carries
direct, synthetic-character mechanism checks for specific scoring rules that
are easy to silently regress without moving the aggregate numbers enough to
notice (e.g. `lunar_charge_gate_ok`, `quick_score_synergy_boost_ok`). Add one
of these whenever a targeted investigation confirms and fixes a specific
mechanism, following the same pattern: build the minimal synthetic team(s)
needed to isolate the one thing being tested (via `_mk(...)`/`team_scores`/
`_quick_score` directly), not the real roster -- the real roster's builds
change by hand between sessions, and a real-roster-dependent anchor would
silently rot.

The scouting-anchor comparison (`best_odds >= random_opp`,
`scouting_advantage` in `test_anchors.py`) must be measured as a **paired**
comparison — `test_anchors.scouting_advantage` calls
`simulate.compare_opponent_policies` (same run indices both arms, same shape
as `compare_arcana_policies`), never two independent batches' aggregate
means. **Lesson for any future A/B measurement in this codebase: always pair
by run index (same `base_seed`, compare `RunResult`s at the same
`run_index`) rather than comparing two independent batches' aggregate
means** — CRN (Invariant 1) exists specifically to make this possible and
cheap; not using it wastes the run budget and can look like a real effect
when it isn't. See `docs/history.md` for the investigation that found this
the hard way.

**Round 5 (2026-08-10): pairing alone wasn't the whole fix.** `mean_diff`/
`z_score` used to be computed over all `n` run pairs, most of which are
byte-identical between arms by construction under CRN whenever the two
policies happened to make the exact same decision that run. A same-batch
arcana A/B once printed `z=+0.00` at `n=15` when only ~3-6 of those 15 pairs
had actually attempted an Arcana Challenge at all -- read at face value that
looks like a confirmed null; the real story is "12 of 15 pairs carried zero
information." `simulate._paired_clear_summary` now takes a required
`diverged(a, b) -> bool` callback -- for `compare_opponent_policies`, did the
two arms fight a different opponent at any act (`RunResult.opponent_choices`,
a new field: the opponent actually fought each main act, in order, always
populated, no extra RNG); for `compare_arcana_policies`, did either arm
actually attempt a challenge (`RunResult.arcana_attempted`) -- and reports
`n_diverged` (the real sample size) alongside `z_score`, now McNemar's test
on discordant OUTCOME pairs only, `None` when there are zero discordant pairs
("no information," not "no effect"). Any pass/fail check built on `z_score`
(e.g. `test_anchors.py`'s `SCOUTING_Z_FAIL_THRESHOLD` check) must treat
`None` as "can't conclude," never as a pass or a fail. **Generalize this to
any future paired-comparison helper**: an outcome-only denominator silently
overstates how much a comparison actually knows.

**Round 5, second pass (2026-08-10): `n_diverged` is scope, not power --
using it as the significance signal buried a decisive result.**
`format_paired_comparison` originally warned whenever `n_diverged / n` fell
under 30% (`LOW_DIVERGENCE_WARN_FRAC`). A real 500-run arcana A/B hit exactly
that: `n_diverged=52/500` (10.4%), so it printed "low statistical power,
treat as inconclusive" -- but of those 52, 11 discordant pairs (outcome-level
divergence, a subset of `n_diverged`) were **unanimous**, all 11 favouring the
same arm. The exact two-sided binomial p-value on an 11-0 split is ≈0.001 --
about as clean a paired signal as this project produces -- yet the fraction-
of-`n_diverged` heuristic had no way to tell that apart from a genuinely
inconclusive 6-vs-5 split at the identical `n_diverged`. **Lesson: statistical
power lives in the discordant-pair count and how lopsided it is, not in what
fraction of the batch happened to diverge in decision at all.**
`n_diverged` (decision-level) is still worth reporting -- it's the
comparison's real *scope*, i.e. how much of the batch this decision ever
touched -- but it is not a substitute for testing the discordant split
itself. Fix: `simulate._exact_mcnemar_p(only_a, only_b)` computes the exact
two-sided binomial p-value on the discordant pairs directly (`math.comb`,
no scipy dependency), returned as `p_value` alongside the existing `z_score`
(kept -- the normal approximation is cheap and roughly agrees at these
counts, but the exact test is what actually gets judged against, since the
approximation is marginal at the single-digit-to-low-tens discordant counts
this project's batches typically produce). `format_paired_comparison` now
reports the conditional effect ("of the N diverged runs, M (X%) changed the
outcome") ahead of the batch-diluted `mean_diff` -- averaging the effect
across every run including the ones where nothing happened is exactly what
made an 11-0 split read as a tiny `-0.022` -- and warns only when
`p_value >= SIGNIFICANCE_ALPHA` (0.05, `analytics.py`) or there are zero
discordant pairs (still "no information," never a confirmed null). New
anchor `test_anchors.paired_comparison_significance_ok` locks this in: same
`n_discordant`/`n_diverged` (11), unanimous 0-vs-11 must not warn, 5-vs-6
must. **Generalize this too**: for any future paired-comparison helper,
judge significance by the discordant split and its exact p-value, never by
what fraction of the batch merely diverged in decision.

**Round 5: does `BestOddsOpponentPolicy` actually have anything to scout?**
Two independent paired measurements had already put the point estimate on
the *negative* side (z=-0.18 at N=400, then z=-0.58 later) -- consistent with
a true null, but also consistent with there being nothing to scout in the
first place. Instrumented every scouted decision across a 500-run batch to
record `max(p) - min(p)` across the presented candidates, scored the exact
way `BestOddsOpponentPolicy.choose` scores them. Result: **the spread is
overwhelmingly near zero** -- median `0.0000`, 88% of multi-candidate
decisions under `0.01`, 98.5% under `0.05`, across 2,968 multi-candidate
draws (out of 4,939 total opponent decisions; the other 1,971 were
single-candidate, i.e. no choice existed at all). All 4 boss acts (3/6/8/10)
have exactly ONE opponent in their `data/season.json` pool, so scouting is
structurally a no-op on every boss -- which `LOOKAHEAD_ACTS`' boss-
prioritization already treats as where marginal win probability matters
most. Among the 6 non-boss acts (pool size 3, `cfg.opponent_choices=2`),
real spread shows up only at act 9 (mean `0.0265`, max `0.70`) and mildly at
act 7; acts 1/2/4/5 are essentially flat (mean spread `<0.002`). **This
points at `data/season.json`'s hand-calibrated `enemy_level`/`total_hp`/
`tags` (already flagged as estimates below), not a bug in
`BestOddsOpponentPolicy`.** It also reconciles with a separately-measured
high `n_diverged` (285/300 in a fresh N=300 run): most runs DO have at least
one act where scouting picks a technically different opponent (any nonzero
`p` gap, even floating-point-noise-sized, changes a strict `>` comparison),
but the typical gap is negligible, so the aggregate effect stays
indistinguishable from zero (z=-1.18, comfortably above the -1.645 fail
threshold). Full distribution and by-act breakdown in `docs/history.md`.
Pools and policy intentionally left unchanged pending a decision on whether
the season's opponent-pool variety is worth recalibrating.

The whale/scuffed clear-rate anchors sit at the rails (100%/0%), which can't
detect a regression that moves the model the wrong direction without crossing
the 98%/2% pass/fail bound. `test_anchors.py`'s `run_summary` (used by
`main()`) prints `avg_acts_cleared` alongside each scenario's clear rate as a
graded, non-saturating signal -- watch that number move even when the
pass/fail line doesn't.

The "realistic" anchor number and a plain `main.py` run on the same roster
should agree (both default to the same policy stack -- `GreedyTeamPolicy`,
`RoleGapRecruitPolicy`, `BestOddsOpponentPolicy`, `LookaheadEconomyPolicy`,
`VigorAwareArcanaPolicy`, and the same `base_seed`). **Settled 2026-08-09 at
matched N=300: exact match (70.0% both), as expected** -- at matched N and
`base_seed` these aren't independent samples that merely need to agree
within noise, they're the literal same computation (Invariant 1), so exact
agreement is the correct expectation, not just a hoped-for outcome. The
68.6%-vs-86.7% figures an earlier snapshot of this file cited were N=35
vs N=15 -- too small on either side for the comparison to mean anything;
see `docs/history.md` for that measurement. Any specific clear-rate
percentage cited anywhere in this project's docs (including this file) is a
snapshot, not a live value; re-measure before trusting one, especially
across a gap of several sessions' worth of changes -- but always compare at
matched N, since an unmatched-N "disagreement" proves nothing either way.

### 7. Artifact modelling stays coarse

Artifacts are compressed to `build_rv` (roll value / archetype benchmark,
clipped 0.3–1.3), `main_stat_weight`, `set_quality`, an optional `crit_value`,
and a boolean `er_ok`. Deliberately coarse: Theatre's flat Blessing Level
bonuses compress build differences, and precision beyond roughly ±15% is
swamped by noise in the fight heuristics. Do not add per-substat simulation.

Two exceptions that are modelled explicitly because they are non-linear:
- **Crit** — `crit_value` captures the CR/CD ratio, which flat RV cannot.
- **ER** — a breakpoint cliff (`er_ok`), not a slope. Below it, rotations
  collapse and output roughly halves.

**This invariant is about the FIGHT MODEL, and an offline calculator that
*derives* those five fields does not violate it (settled 2026-09-06, Task G).**
`tools/strength.py` reads real per-artifact main stats and substats from a
Genshin Optimizer export and compresses them into exactly these five numbers,
once per edit. What Invariant 7 forbids is per-substat simulation in the code
that runs millions of times per batch — so the boundary is enforced
structurally: **`engine.py` must never import `tools/` and never read
`data/characters.json`.** If a change appears to need it to, stop and raise it.
Formulas and their calibration provenance live in `docs/strength_model.md`.

Two rules from that work are worth keeping in this file, because both are
easy to silently re-break:

- **Crit is counted in exactly one place.** `build_rv` excludes CR/CD substats
  whenever the character also gets a `crit_value` (i.e. `role in ("dps",
  "subdps")`, the only roles `char_offense` reads it for). Otherwise crit
  reaches `char_offense` twice, through `artifact_f` and again through
  `crit_f`. Because excluding crit removes roughly half a build's weighted
  rolls, the crit-excluded and crit-included paths need **separate benchmarks**
  (7.0 and 13.0) — using one for both pinned every crit-included character at
  the 1.3 clip.
- **`er_ok` is not derived unless the weapon's ER contribution is known.** Most
  real ER comes from the weapon, GO's weapon data is unusable here (see the
  pipeline note in Architecture), so an artifact-only total is a floor rather
  than an estimate. Deriving anyway produced 17 confident, wrong `False`s. A
  breakpoint boolean flipped the wrong way is worse than no answer, since
  `engine.py` turns it straight into a flat `ER_FAIL_OFFENSE_MULT` — so
  `nonartifact_er` left at its `1.0` default means *not supplied*.
  **Generalize this: a derivation whose inputs are missing should decline, not
  guess.**

  Task G2 (2026-09-06) sharpened that rule in two directions, and both
  generalize:

  **Decline only where you actually cannot decide.** The artifact-only ER total
  is a *floor* — every missing term (weapon substat, kit passive) can only add.
  So a floor already above the requirement PROVES `er_ok` True regardless of the
  weapon, and declining there is declining on a question the data settles. Only
  floor-below-requirement is undecidable. That alone derives 6 of the 22
  characters with artifacts, with no new input.

  **A field that declines needs a stated fallback and must not look measured.**
  `roster.json` has no third state, so something concrete gets written. The
  decision, with the alternatives and why each was rejected, lives in
  `tools/build_roster.FIELD_SOURCES`: **carry the `unconverted` hand value**,
  because it is the user's own assertion and exactly what the roster held before
  the calculator existed — so adopting a derived roster cannot silently move a
  field the calculator did not derive. Where there is no hand value at all the
  permissive default is used and labelled `assumed`, never `hand`. Every
  declined field surfaces in the build's `field provenance` block, in
  `tools/compare_roster.py`'s `source` column, and on the value itself in the
  character editor. Pinned by
  `test_anchors.calculator_declines_rather_than_defaults_ok`.

  **`set_quality` follows the same rule** (it did not, until Task G2 — that
  inconsistency was the bug). An empty `preferred_sets` used to score the 0.7
  floor, conflating "wears no coherent set" with "nobody told us which set is
  right". Now it computes the *ceiling* the best possible preference would
  score: ceiling == floor means no preference could do better, so 0.7 derives;
  anything higher declines and reports the ceiling as the size of the doubt.

- **What the GO export can and cannot supply — re-measured, not remembered**
  (2026-09-06, Task G2). GOOD stores weapons in a **top-level `weapons` array
  keyed by `location`**, the same shape as artifacts, NOT nested per character.
  `tools.import_good.classify_weapons` reads that array and reports what is in
  it, so this stays re-checkable (`--weapons-only`): 51 equipped, **48 starter
  whites at a uniform Lv70/asc4/R1** plus 3 real ones (Arlecchino, Kazuha,
  Bennett). The uniformity is the tell that the block is bulk-defaulted. An
  importer that merely *failed to find* the weapons would produce an identical-
  looking result, which is exactly why this is measured rather than assumed.
  `--import-weapons` exists, is off by default, and never touches
  `weapon.quality`; importing gains **zero** season-eligible characters a real
  weapon.

  **A GOOD weapon entry carries no substat key and no substat value at all** —
  only `key`, `level`, `ascension`, `refinement`. So the weapon's CR/CD/ER
  contribution is unavailable by import at any setting, even for a real weapon,
  and no import fix can move `crit_value` or `er_ok`. That needs hand-entered
  `nonartifact_crit`/`nonartifact_er`, or a weapon stat table plus
  `weapon.name` (empty for every character today). Do not re-open this as an
  import bug.

### 8. Elemental reactions are tiered, not binary

A team either has "some synergy" or "no synergy" is too coarse — it let teams
with zero real interaction (e.g. a Dendro carry next to two Cryo units, which
never react) collect the same bonus as a genuinely strong reaction comp. So the
generic multi-element bonus in `team_scores` is gated on the *carry's own*
element (`role == "dps"`) actually pairing with something on the team:

- `UNHELPFUL_REACTION_PAIRS` — no interaction at all (Dendro×Cryo/Anemo/Geo,
  Anemo×Geo), or one too weak to bother crediting (Dendro×Pyro → Burn). No
  bonus.
- Anything else with 2+ elements present → the modest generic bonus
  (`0.5 * reaction_fit_bonus`).
- `STRONG_REACTION_PAIRS` (Melt, Vaporize, Aggravate/Spread, Stellar-Conduct)
  and `STRONG_REACTION_TRIPLES` (Hyperbloom, Burgeon — these require **all
  three** elements present as a team-wide check, not carry-gated, since they
  deal their own EM-scaling damage independent of who's on-field) → the larger
  `STRONG_REACTION_BONUS`. Plain hydro+electro is ordinary Electro-Charged
  (not in `STRONG_REACTION_PAIRS`); it only promotes to the ATK-scaling
  Lunar-Charged reaction with a team member who carries `LUNAR_CHARGE_TAG` --
  verified against a real-game source that only characters with the
  Moonsign Benediction passive can actually trigger the conversion.
  `data/roster.json` currently tags three converters -- Flins, Ineffa, and
  Clorinde (`lunar_charge`) -- and two enablers -- Aino and Columbina
  (`lunar_charge_enabler`, feeds a converter's uptime via off-field Hydro but
  can't trigger the reaction alone). Check `data/roster.json` itself (not
  this doc, which can drift) before assuming a specific character's
  converter/enabler status -- the hand-edited roster is the source of truth
  and has changed shape more than once already (see `docs/history.md`).
  A lone converter is **not** enough by itself: Lunar-Charged requires an
  enabler alongside the converter (e.g. Aino) or a second converter -- a lone
  converter with no backup falls back to the ordinary generic-synergy tier,
  same as any other hydro+electro team with no converter at all. A **full
  stack** -- two converters *and* an enabler together, e.g. "Aino + Flins +
  Ineffa" -- gets an additional `LUNAR_CHARGE_FULL_STACK_BONUS` on top of
  `STRONG_REACTION_BONUS`, modelling the confirmed "stack every
  Lunar-Charge piece" real-game synergy.

Layered on top, but as a **separate, smaller mechanism**: the Brilliant
Blessing reaction-upgrade system (`REACTION_BLESSING_LEVEL_BONUS`, applied
in `apply_blessing_state`) buffs a reaction whenever both its elements are
present on the fielded team, regardless of who's carrying — this models the
blessing's real behaviour (a battlefield-wide proc-based buff, not a
carry-specific multiplier), and is deliberately not merged into the tier logic
above. Exception: the hydro-electro blessing only covers plain Electro-Charged,
not Lunar-Charged — `apply_blessing_state` skips it when a `LUNAR_CHARGE_TAG`
teammate is present, per an explicit user correction (the two are different
reactions in this model).

This is still coarse (no elemental mastery stat, no reaction-specific damage
math) — it's a relative ranking of "does this comp's elements actually help
the person dealing the damage," not a reaction damage simulator. Extend the
pair/triple sets rather than adding a new mechanism when new reactions matter
(e.g. new-nation kits).

**Hard reaction gates, separate from the soft tier system above:**
`HARD_GATE_TAGS` (in `engine.py`) maps an opponent tag (e.g.
`requires_freeze`, `requires_overload`) to the element pair that must be
present, applying `HARD_GATE_PENALTY` (0.3 -- much harsher than any soft
bonus) if the team satisfies *none* of them. This models a boss that's only
reliably beatable with a specific reaction online, distinct from
`wants_freeze`/`wants_electro_charged` which are a bonus on an otherwise-normal
fight, not a requirement. Current season example: Hiljetta (act 6) needs
Freeze or Overload or the fight is nearly unwinnable -- verified via direct
`team_scores` testing (no reaction ~2.7% win chance, Freeze ~50%, Overload
~100%).

**`wants_lunar_charged`** (confirmed by the user): Knuckle Duckle (act 3) is
very, very difficult without Lunar-Charged specifically -- not just any
hydro+electro presence. This can't reuse the `HARD_GATE_TAGS` dict, which
only checks elemental presence (`pair <= have`): a team can have
hydro+electro on the field and still only be doing plain Electro-Charged if
no converter is actually stacked with backup (see the Lunar-Charged gate
above). So it's checked as its own block in `team_scores`, keyed off the same
`lunar_charge_active` flag the reaction tier itself computes, applying
`HARD_GATE_PENALTY` (reusing the constant, not a new one, per Invariant 2)
when it's false.

Because that exception now has two readers outside `team_scores` —
`policies._upcoming_hard_gate_tags`'s scarcity premium and the season editor's
tag vocabulary — `engine.py` exports `ACTIVATION_GATE_TAGS` (currently just
`wants_lunar_charged`) and `ALL_HARD_GATE_TAGS` (that plus `HARD_GATE_TAGS`).
These are **descriptive metadata about existing behaviour, not a mechanism**:
they exist so nobody has to re-list the exception inline a third time, and
adding a name to them alone does nothing. A genuinely new hard gate still means
editing `team_scores`.

**Asked and settled during Task H (2026-09-06): should the gate mechanism be
generalised to "requires reaction R as actually ACTIVE"? No — keep
special-casing.** It would be an abstraction over N=1: Lunar-Charged is the only
reaction in this model with an activation condition beyond element presence, so
the second example that would show what shape the abstraction wants doesn't
exist yet. (Lunar-Bloom, hydro+dendro, is the plausible future one; a season
with it is the point to revisit.) It would also mean changing core fight-model
code as a side effect of building a UI. Cost of not generalising is small and
non-structural, and is what the two constants above absorb.

**Matchup-specific element exclusions:** an `aerial` opponent needs a
`"ranged"`-tagged team member (`MISSING_RANGED_PENALTY`), but `aerial_hydro`
additionally excludes hydro-element ranged members from satisfying that
check -- a same-element hit doesn't react against a target already carrying
that element (current season example: act 8's Hydro-Warded detection
devices, where a ranged Hydro character like Yelan doesn't help but a ranged
Pyro/Cryo/Electro character does, earning `HYDRO_WARD_BREAK_BONUS` on top).
Verified via raw offense comparison (logistic saturation hides this at the
`p_win` level for a strong team, so check `team_scores` directly, not
`win_probability`, when testing a change like this).

**Character-specific kit bonuses, layered on top of the generic tier system:**
a few supports have a real, named kit effect that the generic
`SUPPORT_TEAM_AMP`/reaction-tier math doesn't capture on its own. These are
deliberately small, individually named rules (per the "Working style" note
below), not a generalised framework -- extend by adding another one
alongside these, don't build an abstraction until a second character
actually needs the *same* shape:

- **Chevreuse** (`buff_elements` on `Character`, checked in `team_scores`):
  her Overload RES-shred + ATK% specifically requires the team be
  *exclusively* within her buffed elements (`have <= set(c.buff_elements)`,
  a full-subset check, not a presence check) -- verified against her real
  kit text. `ELEMENT_LOCKED_TEAM_BONUS` applies only then; outside that she's
  still a fine generic support via the flat `SUPPORT_TEAM_AMP`. Empirically
  (1500-run batch), she's fielded very often but her lock fires only ~2.7% of
  the time she's on a team -- expected, not a bug: a season with only 2
  pyro-capable roster members (her and Arlecchino) makes full pyro/electro
  exclusivity a genuinely narrow archetype, and `GreedyTeamPolicy` is myopic
  (can't plan a multi-act commitment to it). Kazuha, by contrast, has no
  `buff_elements` -- his real kit is genuinely universal/element-agnostic,
  confirmed via research, so leave him untagged.
- **Citlali** (`CITLALI_REACTION_TAG` = `"cryo_res_shred"`): her kit-native
  (not artifact-dependent) Hydro/Pyro RES shred on Frozen- or Melt-afflicted
  enemies, gated on presence of either pair (`{hydro,cryo}` or `{pyro,cryo}`
  in the fielded team's elements) rather than a full-team lock -- a looser
  OR-gate than Chevreuse's, which is why it actually fires ~88% of the time
  she's fielded (verified on the same 1500-run batch): Freeze is one of this
  season's 3 core reaction pairs, so it's usually already present anyway.
- **The Lunar-Charged converter/enabler split** described above is this same
  pattern, just gating tier promotion rather than a flat bonus.
- **Hexerei: Secret Rite** (`HEXEREI_TAG`/`HEXEREI_PAIR_BONUS`, added
  2026-09-06). Verified against live sources: a v6.2 "Luna III" system where
  each Hexerei character unlocks their buff permanently via a "Witch's
  Homework" quest, but **the effect only fires with 2+ Hexerei characters in
  the same party** — so it's a team-composition gate (same shape as the
  Lunar-Charge converter+backup rule), not something that can be folded into a
  per-character multiplier. Known Hexerei characters are listed in
  `tools/character_model.HEXEREI_CHARACTERS`; of those, only Fischl and Mona
  are eligible for a hydro/electro/cryo season, so expect it to fire about as
  rarely as Chevreuse's element lock. `tools/build_roster.py` emits the tag
  **only** when `kit_unlocks.hexerei` is true in `characters.json`, so the rule
  is genuinely inert until the quests are done on the account — an un-unlocked
  Hexerei character scores exactly the same as a non-Hexerei one
  (`test_anchors.hexerei_pair_gate_ok` asserts that equality directly, not just
  an inequality). Measured size with both tagged (N=300, paired CRN, reference
  season/roster): clear rate 79.0% -> 79.3%, discordant outcomes 4 lost / 5
  gained, exact McNemar p=1.000 -- indistinguishable from zero, because the
  gate needs both of the same two off-field sub-dps on the same 4-slot team.
  Judge it by the anchor, not by that batch.

Kit unlocks generally (`kit_unlocks` in `characters.json`) are **permanent,
per-character, account-level unlocks from game updates — NOT per-season Theatre
buffs**, verified 2026-09-06. A season change does not invalidate them, so they
need no season-scoped storage. The other one, **Witch's Revelation** (v6.7,
quest at Barbeloth, Lv70+ — Wriothesley, Yae Miko, Qiqi, Cyno, Beidou, Diona,
Mizuki), is always-on once unlocked and folds into `kit_quality`.

**Known gap, re-checked and re-scoped 2026-09-06 (Task G2): THREE of the seven
are team-wide, not one.** Verified against live sources rather than assumed:

- **Qiqi** — while Herald of Frost is on the field, the whole party's
  Superconduct/Stellar-Conduct reaction DMG is +50%.
- **Diona** — party members triggering Superconduct/Stellar-Conduct auto-fire
  her Icy Paws, and her burst buffs the team's reaction damage.
- **Yumemizuki Mizuki** — nearby party members gain +10% of her own Elemental
  Mastery while she is in Dreamdrifter.

The other four (Wriothesley, Yae Miko, Cyno, Beidou) are self-only and do fold
into `kit_quality` correctly. None of the three is modelled. A proposed shape
for the Qiqi/Diona pair — one named rule in Invariant 8's family, keyed off a
tag plus an element-presence check — is written up in `docs/history.md`'s
2026-09-06 Task G2 entry; **proposed, not implemented, and deliberately not
urgent**, because all three of the following are currently true: the live
season is hydro/electro/**dendro** so Superconduct/Stellar-Conduct is no longer
one of the three upgradable pairs, Qiqi and Diona are cryo and so not
season-eligible, and every `kit_unlocks.witchs_revelation` on the account is
still `false`. It would bite on the *reference* season (hydro/electro/cryo),
which is where the anchors live — so implementing it means re-measuring them.

A support whose bonus is team-composition-gated like these can score low on
raw individual power and never enter `GreedyTeamPolicy`'s combinatorial
search at all -- see the `_quick_score`/`QUICK_SCORE_SYNERGY_BOOST` note
under "Working style" below for the resulting search-pruning fix.

### 9. Character rarity and constellations are not uniform value

A 4-star and 5-star at equal investment are not equally strong, and neither
are their constellations equally valuable level-to-level or rarity-to-rarity.
Both are modelled as offense-only multipliers in `char_offense` (rarity/cons
don't meaningfully change sustain-role value, so a 4-star healer isn't
penalised the way a 4-star sub-DPS is):

- `RARITY_OFFENSE_MULT` (`{5: 1.0, 4: 0.80}`, ESTIMATE): 5-star kits simply
  hit harder at equal investment (bigger base multipliers, more scaling
  talents).
- `CONS_BONUS_5STAR`/`CONS_BONUS_4STAR` (ESTIMATE, per explicit user
  guidance): constellations are not a uniform per-level ramp, and the gap
  between rarities is large, not incremental. A 5-star C6 is frequently
  build-defining; a 4-star C6 is a good-not-transformative capstone. Reward
  C1/C2/C6 most (5-star C6 hardest of all), C4/C5 least, for 5-stars; reward
  C6 most for 4-stars. `_constellation_multiplier` sums the tuple's marginal
  per-level bonus up to the character's actual constellation (index 0 = C0,
  always 0).

Same coarseness spirit as Invariant 7 -- a relative ranking, not a
per-constellation damage simulator. If a specific constellation effect turns
out to matter enough to model directly (e.g. a kit-transforming C2/C6), treat
it the same way Invariant 8's character-specific kit bonuses are handled: a
small, named, opt-in rule (a new tag), not a change to the generic tables.

**`kit_quality` is the third axis here, and it must not re-encode the first
two** (added 2026-09-06, Task G). Kits are not equal even at the same rarity
and investment: release order correlates with power imperfectly, and some older
5-stars (Arlecchino, Neuvillette) are still top-tier while others have aged
badly. `Character.kit_quality` is a per-character multiplier for exactly that —
**per-character build data like `weapon_quality`, not a balance constant, so
Invariant 2 does not apply to it.** It lives in `data/characters.json` and is
written through to `roster.json`. Full anchored scale in
`docs/strength_model.md`; 1.0 = a solid contemporary kit, 1.3 = defines the
meta, 0.55 = essentially a body.

**The split with `RARITY_OFFENSE_MULT` is the load-bearing part:
`RARITY_OFFENSE_MULT` owns the ENTIRE 5-star-vs-4-star gap, and `kit_quality`
expresses kit quality *within* a rarity tier only.** A top-tier 4-star and a
top-tier 5-star both sit near 1.25, and the 0.80 multiplier stays the only
thing separating them — e.g. Fischl at `1.25 x 0.80 = 1.00` effective against
Mona at `0.70 x 1.00 = 0.70`, a great 4-star kit beating a dated 5-star one.
If `kit_quality` also encoded "5-stars hit harder," every 4-star would be
multiplied down twice.

Unlike rarity/constellation, `kit_quality` applies to **both** `char_offense`
and `char_sustain`. A kit can be dated at healing just as at damage, and a
healer's `ROLE_OFFENSE_WEIGHT` of 0.05 would leave an offense-only version
unable to say so.

---

## Game mechanics being modelled

- **Vigor**: each character has 2 stacks, one consumed per battle. 10 acts × 4
  slots = 40 deployments against a 28–32-character pool. Where vigor is spent
  is the core strategic problem, and now interacts directly with the shop
  economy (see Invariant 5) since recruiting is no longer free/guaranteed.
- **Roster**: 28 minimum, 32 maximum. Each account character above the
  minimum raises Blessing Level's static component.
- **Opponent pools**: each act presents a weighted-random subset of its pool
  per attempt (`draw_opponents`) -- what the game calls "battle cards," one
  per pool entry, always at least one -- and the fielded team is chosen after
  seeing which specific opponent(s) are on offer, so team choice and opponent
  choice are each real decisions, not fixed.
- **Fantasia Flowers & the shop phase**: the between-act currency. Start with
  `start_flowers` (100, confirmed), earn `flowers_per_act_clear` per win
  (ESTIMATE). Each break, a panel of `event_slots_per_break` (4, CONFIRMED)
  cards is drawn: recruit broadly or by element, a Wondrous Boon, or a
  Mystery Cache (free) / Rare Mystery Cache (paid, 40 flowers). **A Wondrous
  Boon always names one specific reaction to upgrade** (confirmed by the
  user) -- there is no generic-buff boon variant; a card can be a dead draw
  if the player isn't invested in that reaction. Once every season reaction
  is at `reaction_max_level`, the "boon" kind stops being drawn at all
  (`economy._any_boon_upgradable`) rather than offering an unpurchasable
  card. The player picks **at most one** card from the panel; picking any
  card -- including the free Mystery Cache -- redraws a fresh panel of 4 for
  another round, repeating until the player stops or can't afford/doesn't
  want anything on offer (CONFIRMED -- `economy.run_shop_phase`'s draw → pick
  → refresh loop). Chaining several picks (including several Mystery Caches)
  in one break has no real cap (CONFIRMED) -- `MAX_PANEL_ROUNDS` is a
  defensive safety valve only, not a game rule, and logs a `stop` event if it
  ever actually trips. A **reroll** discards the whole current panel for a
  fresh one *without* picking, drawing from the run-wide `start_rerolls`
  budget (2, confirmed) rather than redrawing a single slot. Both Mystery
  Cache tiers resolve to a **single** random outcome rather than a real
  2-choice pick, per an explicit simplification request -- the outcome
  categories this sim models (bonus flowers, vigor restore, extra reroll,
  more offer options, a flat Blessing Level point, a free recruit) are
  confirmed real, their weights/amounts are not. A Rare Mystery Cache is the
  only source of extra rerolls beyond the starting 2. The real event list
  (wiki-sourced) contains no standalone "lose all your Flowers" outcome and
  no standalone recruit-lockout outcome (the one lockout-shaped real event,
  "Consecutive Countermeasures", is a compound card -- a free boon that ALSO
  locks out recruiting, not a pure negative) -- neither is in
  `models._default_mystery_outcomes`/`_default_rare_mystery_outcomes`. That
  real list is considerably richer than what this sim models (per-event-type
  Fantasia Flower cost discounts, characters cycling back to the Alternate
  Cast, compound bundled effects/drawbacks, a guaranteed-category pity
  mechanic) -- see "Known open questions" for the full list and what's still
  unmodeled; `free_recruit` in particular is kept as a coarse,
  confirmed-imprecise approximation (every real recruit-granting event costs
  something), not yet narrowed.
- **Brilliant Blessing reaction upgrades**: exactly 3 upgradable reactions,
  derived from the season's 3 elements pairwise (`engine.season_reaction_pairs`)
  -- for the current hydro/electro/cryo season: Freeze, Superconduct/
  Stellar-Conduct, Electro-Charged/Lunar-Charged (with the Lunar-Charged
  exemption noted in Invariant 8). Each levels 1→4 (confirmed), each level a
  separate boon purchase.
- **Opening Characters**: 6 designated per season, receive a Fantastical
  Blessing. Trial versions exist for unowned ones and are modelled as ordinary
  roster entries with fixed builds (`is_trial` flag exists but isn't read by
  any logic yet).
- **Supporting Cast**: borrowed friend unit, excluded from vigor-restore
  effects (`is_support_cast`, now actually read -- `economy.resolve_mystery`'s
  vigor-restore outcome filters these out).
- **Special Guests**: off-element, and buff effects on them are doubled.
- **Recruitment is gated, not automatic**: recruiting now costs Fantasia
  Flowers and competes with boons/mystery-cache purchases for a shop phase's
  limited slots and budget -- `EconomyPolicy` decides whether to buy a
  recruit-kind slot at all; `RecruitPolicy` (unchanged) still decides *which*
  offered character to take once a recruit purchase is made.
- **Stella** is approximated as an overkill threshold (`offense_ratio >=
  stella_ratio`), not a timing model. Deliberate: clear-time simulation was
  judged not worth the complexity.
- **Arcana Challenges** are optional bonus fights, each unlocked after a
  specific act and attemptable through the break before the final act.
  Confirmed by the user: **they consume real vigor per attempt, the same as
  a normal fight, and are not freely retryable** — a not-yet-cleared
  challenge may be re-attempted at a later act-break up to
  `cfg.arcana_max_restarts` (2, default) more times beyond the first, a knob
  kept separate from `max_restarts` (which still governs the instant,
  same-attempt reroll within one fielding decision, at no extra vigor cost)
  per the same rewind/restart-budget-separation principle. So they're rolled
  as a normal sampled fight (`ArcanaPolicy` + `cache.evaluate`), not modelled
  as a capability max — see Invariant 5 for the resulting vigor arithmetic.
  **Confirmed by the user (2026-08-10): Arcana Challenges grant nothing that
  feeds back into clearing the main 10 acts within this sim's scope** — no
  flowers, no Blessing Level, no vigor restore, no recruit (`ArcanaChallenge`
  in `models.py` carries no reward fields, and the arcana-handling block in
  `simulate.py`'s run loop only decrements vigor and updates
  `cleared_arcana`/`arcanas_cleared`). This is accurate to the real game —
  their actual reward (end-of-run currency/materials) sits outside what a
  clear-rate simulator tracks — so within this model, attempting one is pure
  cost with zero in-run benefit, and the sim's clear-rate objective and a
  player's "complete both arcana" objective are genuinely different goals.
  A paired A/B (`compare_arcana_policies`, N=500) confirms this in practice:
  attempting is a net negative for clear rate (exact p=0.0127; see
  `docs/history.md`'s 2026-08-10 entry) — `VigorAwareArcanaPolicy`
  prioritizes finishing the main 10 acts and only *intends* to spend vigor on
  a challenge when it provably won't cut into what the remaining acts (and
  other pending challenges) still need, but the measured 3-vs-14 discordant
  split shows it is currently attempting into clear-rate-costing situations
  more often than it's finding genuinely free ones — flagged as a policy-fix
  follow-up, not yet applied (see the vigor-sufficiency check described
  next, which counts fieldable bodies rather than the strength of team those
  bodies can actually form). Individual
  challenges can have their own hard requirements on top of the normal fight
  math -- e.g. Lunar Arcanum I is a continuous, unhealable-by-shield
  HP-drain encounter (`HP_DRAIN_TAG` on the `ArcanaChallenge`): a real Healer
  (`role == "healer"`, deliberately *not* including shielders -- a shield
  doesn't stop a continuous drain) is close to mandatory, or a
  self-sustaining DPS (`SELF_HEAL_TAG`, e.g. Arlecchino, who heals off her
  own HP-cost kit) can survive alone while the rest of the team runs on
  borrowed time (`HP_DRAIN_SELFHEAL_ONLY_PENALTY` on everyone but them);
  with neither, the fight is crushed toward the logistic floor
  (`HP_DRAIN_NO_SUSTAIN_MULT`) rather than hard-coded to `p=0`, so it still
  flows through normal resolution.
- **Elemental reactions**: tiered synergy bonus described in Invariant 8,
  plus the hard-gate and character-specific-kit mechanisms layered on top
  (also Invariant 8).
- **Multi-DPS teams**: only one DPS-role character can really be on-field/
  rotating in a real rotation, so a second (or third) one is mostly bench
  filler, not real co-carry offense. Rather than a flat team-wide penalty,
  `team_scores` docks the *weaker* extra DPS's own offense hard
  (`WEAK_EXTRA_DPS_PENALTY`, by raw `char_offense` rank) and leaves the
  strongest DPS untouched -- low but nonzero, so it's still better than
  leaving a slot empty, but the team should usually prefer only one real
  carry. Verified empirically (1500-run batch): in 97.5% of sampled
  multi-DPS selections, a fewer-DPS alternative scored comparably or better,
  confirming the penalty produces the intended "harmless filler" behaviour
  rather than a wrong choice being forced. `carry_element` (which DPS's
  element determines reaction-tier synergy, just above in `team_scores`)
  must use this SAME char_offense-ranked "who's the real carry" ordering,
  not just whichever dps-role character happens to come first in the
  team's iteration order -- fixed 2026-08-09 after
  `test_anchors.parallel_determinism_ok` caught a real bug where it didn't
  (see Invariant 1 and `docs/history.md`).
- **Dependencies between team members**: a character can require something
  from the rest of the team to function, modelled as a tag + a check against
  `has_healerish` (`role in ("healer", "shielder")`) or similar, applying a
  soft offense penalty if unmet -- e.g. `needs_healer` (`NEEDS_HEALER_PENALTY`,
  Skirk's Finale of the Deep can't sustain itself without one). This is a
  *soft* bonus-style penalty, distinct from the *hard* HP-drain gate above
  (which deliberately excludes shielders) -- pick whichever shape actually
  matches the real mechanic being modelled rather than defaulting to one.

---

## Roadmap

Layers are added in this order. Each should visibly move the numbers; if it
doesn't, something is miswired.

1. ~~Vertical slice: data structures, two-scalar difficulty, greedy policies,
   run loop, traces, anchors~~ — done
2. ~~Per-fight restarts~~ — done
3. ~~Opponent pools + matchup-aware opponent choice~~ — done, out of original
   sequence (driven by wanting realistic per-act variety once real season data
   landed). `OpponentPolicy` sits alongside `TeamPolicy`/`RecruitPolicy`.
4. ~~Elemental reaction tiers~~ — done, also out of sequence (found via trace
   inspection: a team with zero real elemental synergy was scoring the same as
   one with a genuine reaction). See Invariant 8.
5. ~~Best-run tracking + per-boss winning-team aggregation~~ — done.
   `simulate_many` returns a `SimulationOutput` with `best_run` (re-simulated
   deterministically via CRN) and `boss_stats` (winning team frequency per
   boss act, aggregated across *all* runs, not just traced ones).
   `representative_run` exists alongside it: `best_run`'s ranking
   (`_run_rank_key`) explicitly prefers more arcanas cleared/stellas/
   progress, which systematically surfaces a run that got there on
   favorable rolls -- the least informative trace to eyeball for "do team
   choices look sane." `representative_run` is the median run by
   `acts_cleared` among clean (no-restart) runs instead (`main.py` prints
   both).
6. ~~Boon layer~~ — done. Fantasia Flowers, event-card panels, Mystery Caches,
   leveled reaction-upgrade Brilliant Blessings, a run-wide reroll budget, and
   `LookaheadEconomyPolicy` deciding what to buy. Not the originally-sketched
   typed-effect-card JSON design (below) -- landed as concrete dataclasses in
   `models.py`/`economy.py` instead, since the confirmed mechanic turned out
   to have a small, fixed set of card kinds rather than an open-ended effect
   language. `is_support_cast`'s vigor-restore exclusion is now read.
7. **Lookahead policies for team/recruit choice** — score a team as (win prob
   now) − (expected value of those units in remaining acts). Note random
   recruitment means reasoning about *expected* future roster, not known
   future roster. (`LookaheadEconomyPolicy` already does this for *economy*
   decisions; this item is the analogous upgrade for `TeamPolicy`/
   `RecruitPolicy` themselves, which are still greedy/myopic.)
8. **Rewind-to-checkpoint** — distinct from restarts. A rewind restores cast,
   vigor and flowers to the last boss checkpoint, so it grants fresh attempts at
   *every* act since that checkpoint, not just the failed one. Keep the restart
   and rewind budgets as separate knobs. Currently RNG is re-rolled on retry; if
   clear rates run hot, switch to replayed draws.
9. ~~Arcana challenges~~ — done. Wired into the run loop as a normal sampled
   fight (not a capability max — see the "Arcana Challenges" bullet above),
   gated by `VigorAwareArcanaPolicy` and a dedicated `arcana_max_restarts`
   retry budget separate from `max_restarts`.
10. **Leave-one-out analytics** — rerun with each character removed; the drop in
    clear rate is that character's marginal value. Requires CRN to be
    meaningful. **Do the arithmetic before starting this:** at the current
    per-run cost (~5 runs/sec parallel, see the performance note above), a
    30-arm leave-one-out at 1000 runs/arm (30,000 runs) is roughly 1.5-2
    hours -- real, but no longer the ~10-hour figure an earlier snapshot of
    this file cited before this pass's speedups. Before reaching for an
    approximating pre-filter, consider the cheaper option that
    fits this project's own stated rationale (see "What the program does" --
    comparative analytics survive miscalibration because systematic bias
    mostly cancels between arms): leave-one-out arms don't need
    `LookaheadEconomyPolicy`'s full fidelity if that rationale holds, since
    only the *ordering* of arms matters, not each arm's absolute accuracy.
    Run the 30 arms with a cheap, deterministic economy policy instead, and
    validate once that the resulting character ranking agrees with the
    expensive policy on a small (~5-character) subset before trusting the
    full run. That keeps the expensive, real-fight-model policy for outputs
    where absolute behaviour matters (the headline clear rate, single-run
    traces) and buys the speed only where ordering is all that's needed.
    Not yet implemented -- this is guidance for whoever picks up this item,
    not a promise the cheap policy already exists.
11. **Build sensitivity** — bump one character's investment one tier, re-sim.
    "Levelling X's talents adds +9% clear rate" is the highest-value output.
    Now considerably cheaper to express: bump a field in
    `data/characters.json`, re-run `python -m tools.build_roster`, re-sim.
12. ~~Character/season data model + offline strength calculator~~ — done
    2026-09-06 (Task G), out of sequence: the foundation for item 13.
    `data/characters.json`, `tools/`, `docs/strength_model.md`, the frozen
    reference season/roster, `kit_quality`, and the Hexerei gate. **No UI** --
    that was explicitly out of scope for that task.
13. ~~Editor UI~~ — done. Launcher and *season* editor 2026-09-06 (Task H);
    *character* editor 2026-09-06 (Task I). `python main.py` with no arguments
    shows the three-option menu and all three options work. See "The launcher
    and the editors" above for the architecture, the save-then-regenerate order,
    and the GO import ownership table. Not built, and deliberately out of scope:
    character comparison, team planning, optimisation — this is a data editor,
    and team selection is item 7's territory.

---

## Known open questions

- Logistic steepness (`logistic_k`, currently `7.0`) is doing enormous work and
  is only roughly tuned. Too sharp makes the sim deterministic; too flat washes
  out all character-level signal. It was nudged up once already (from `6.0`)
  to punish barely-functional teams harder — revisit if realistic clear rate
  drifts too far from what actually feels right in-game.
- `data/season.json`'s `enemy_level`/`total_hp`/`tags` are hand-calibrated
  estimates, not sourced from any published number — the wiki gives lineup
  variety and advantages text, not the sim's internal balance units. Re-check
  these whenever a new season's data gets pasted in.
- `SimConfig.offers_per_event` is dead: nothing in the codebase reads it
  anymore (a leftover from the pre-shop-phase free-recruit loop, Roadmap
  item 6). Either remove it or repurpose it; don't add logic that
  reads it without first checking whether it still means what its name
  implies.
- Character `tags` include `"aoe"`, `"single_target"`, `"battery"`, and
  `"shield_breaker"`, but no logic in `engine.py`/`policies.py` currently
  reads them — they're inert. Either wire them up (e.g. reward `"aoe"`
  against high-`enemy_count` fights, which already get harder via the
  `spread` multiplier in `act_requirements`) or stop adding them. For
  contrast, the character tags that *are* live: `"ranged"`, `"off_field"`/
  `"on_field"`, `"needs_healer"`, `"lunar_charge"`/`"lunar_charge_enabler"`,
  `"self_heal"`, `"cryo_res_shred"`, `"hexerei"` -- `Character`'s docstring in
  `models.py` splits the two lists explicitly, and
  `tools/validate_characters.LIVE_TAGS`/`INERT_TAGS` now enforces the split
  (an unknown tag in `characters.json` is a hard validation error, so a tag
  can no longer be added to the data without something being taught to read
  it). Check those, not this doc, which can drift.
- **The character pipeline's inputs are only partly filled in** (2026-09-06,
  Task G -- these are user-input gaps, not bugs, and each has a named field
  waiting for it). As of Task I every one of them is a field in the character
  editor with the explanation attached, and the ones that matter are surfaced
  as validation warnings rather than left to be noticed; filling them in is
  now a UI session, not a hand-edit:
  - `kit_quality` is 1.0 for all 29 except ~10 worked examples. It encodes the
    user's judgement about kits, so it can't be auto-populated.
  - `nonartifact_crit` carries only the ascension stat, and only for 8
    pre-6.0 characters where the value was certain; `nonartifact_er` is
    unset for everyone. Both are missing the weapon's secondary stat, which
    GO's export cannot supply here **at any setting** -- confirmed 2026-09-06,
    see Invariant 7's export note. This makes every derived `crit_value` an
    UNDER-estimate of unknown size, so the comparison table's `crit_value`
    column cannot yet be adjudicated; and it is why `er_ok` declines wherever
    the artifact-only floor sits below the requirement (10 of 15 eligible
    characters with artifacts).
  - `preferred_sets` is empty for 9 characters with artifacts. Seeding it from
    whatever is equipped would make the field self-fulfilling, so it stays
    unfilled -- but as of Task G2 the missing field makes `set_quality`
    DECLINE rather than score the 0.7 floor, because 8 of the 9 wear a 2+2 or
    a 2pc that a stated preference could score 0.78-0.85. Only Layla (one
    piece equipped) genuinely derives the floor.
  - `archetype` was assigned for all 29 and reviewed against equipped main
    stats, which caught two wrong ones (Neuvillette and Columbina are
    `hp_scaler`, not `crit_dps`/`atk_support`). Worth re-checking whenever a
    character's build changes.
- Whether opponent/challenge tags need to be richer than the current set --
  `wants_freeze` / `wants_electro_charged` (soft bonus) / `requires_freeze` /
  `requires_overload` / `wants_lunar_charged` (hard gate, Invariant 8) /
  `aerial` / `aerial_hydro` / `shielded_pyro` / `heavy_pressure` / `grouped` /
  `hp_drain` -- e.g. an explicit "wants Stellar-Conduct" soft tag for
  bosses, mirroring `wants_freeze`, rather than relying purely on the
  always-on `STRONG_REACTION_PAIRS` bonus. (Knuckle Duckle's
  `wants_lunar_charged` closes exactly this gap for one specific boss; the
  general question remains open for other reactions/bosses.) **As of Task H
  the season editor surfaces this directly**: a season reaction pair with no
  opponent tag is drawn as a disabled row saying no act can ask for it, so on
  the current season Superconduct/Stellar-Conduct is visibly un-requestable
  in the UI rather than only noted here.
- **The real Mystery Cache / Wondrous Boon event catalog is much richer than
  this sim models** (per wiki research). Categories seen there this sim does
  NOT model at all: per-event-type Fantasia Flower cost discounts/surcharges
  (e.g. "Companion Events cost 10 fewer Flowers, Blessing Events cost 10
  more"), characters with 0 Vigor cycling back to the Alternate Cast
  (re-recruitable later, possibly with restored Vigor -- a mechanic this sim
  has no equivalent of), compound bundled effects with an explicit tradeoff
  (e.g. a free Wondrous Boon that also locks out recruiting for the rest of
  the run -- the real shape of what this codebase used to model as a
  standalone, no-upside `recruit_lockout`), a guaranteed-category pity
  mechanic ("one future offer is guaranteed to be a Companion event"), and
  reset/reroll charges scoped to a specific event *type* rather than the
  whole panel. `free_recruit` as currently modeled (unconditionally free,
  full Vigor, no drawback) has no clean real analogue either -- every real
  recruit-granting event costs something (consumes all current Flowers, or
  comes with a lockout). None of this has been reconciled against the sim
  yet -- it's a real gap, not something to silently patch over one field at
  a time; treat it as a dedicated future round (a fuller Mystery Cache /
  Wondrous Boon rebuild), not something to nudge via `EconomyConfig` tweaks
  piecemeal.
- **Card-weight dynamics are likely a bigger source of mid-game (acts 1-9)
  variance than raw enemy HP/level, per the user's own playtest experience
  (2026-08-10) -- see `docs/history.md` for the full investigation this
  came out of.** Confirmed by live research: real Companion Events only
  ever offer characters from the Alternate Cast set at the start of the
  challenge -- there is no event that recruits a character from outside
  that pre-set pool. This sim's `unrecruited` bench already models that
  same pre-set-pool concept (it's `roster.json` minus the 6 openers, fixed
  before the run starts), so `recruit_broad`/`recruit_elemental` aren't
  actually drawing from "anyone in the game" the way the name might
  suggest -- this part isn't a bug. Two further hypotheses from the same
  playtest report, NOT verified against any public source (deep
  datamined-probability territory that guide sites don't cover) and NOT
  applied to `EconomyConfig` -- flagged for a future investigation, same
  "dedicated round, not a piecemeal tweak" caveat as the rebuild above:
  (a) Mystery Cache draw chance may decay within a single run after each
  one taken (the user's mental model: an first-draw rate multiplied by
  some factor <1 per repeat, softly capping around 8-10 caches per run,
  consistent with the real "Fate's Unpredictable Favor" achievement
  requiring 8+ in one clear existing at all but not proving the decay
  shape); (b) recruit-card (Companion Event) draw weight may fall as
  current cast size grows, with boon-card weight rising to fill the gap --
  the user reports rarely fielding more than 12-15 characters in real play,
  well under both `data/roster.json`'s 29 and this sim's ~23-character
  average end-of-run active roster (2026-08-10, N=2000, default policy
  stack) -- which would mean `event_type_weights` should be a function of
  current roster state, not the flat static weights `EconomyConfig` uses
  today. If acts 1-9 ever need real recalibration, try this lever (dynamic
  `event_type_weights`) before raising `enemy_level`/`total_hp` -- the user
  explicitly does not want HP/level touched on the current evidence, and
  separately wants real enemy HP + elemental RES% importable in a future
  session (not this one).
- **`EconomyConfig` numeric fields are mostly estimates**, confirmed against
  live research only for: `start_flowers=100`, `cost_recruit_broad=60`,
  `cost_boon=60`, `cost_rare_mystery=40` (free Mystery Cache = 0),
  `start_rerolls=2` (run-wide), `+1` reroll per Rare Mystery Cache, reaction
  levels `1..4`, Blessing Level `+2`/extra roster slot and `+1`/boon, offer
  counts (3 broad / 2 elemental / 3 boon). Everything else --
  `cost_recruit_elemental`, `event_slots_per_break`, `flowers_per_act_clear`,
  `event_type_weights`, the Mystery Cache outcome tables,
  `REACTION_BLESSING_LEVEL_BONUS`, `blessing_power_per_level`, and all of
  `LookaheadEconomyPolicy`'s heuristic knobs -- is a calibrated guess. The
  supply-side numbers (`event_slots_per_break`, `event_type_weights`,
  `flowers_per_act_clear`) are load-bearing for the vigor-sufficiency
  constraint in Invariant 5, not just flavour; re-verify anchors after
  touching them.
- `LookaheadEconomyPolicy`'s boon valuation reuses whatever team
  `team_policy.select` already picks under the *current* (pre-purchase)
  state -- it doesn't re-select a team under the hypothetical post-purchase
  state. This means a reaction upgrade can look worthless even when a
  differently-composed team would benefit, if the currently-best team happens
  not to use that reaction's elements, or is already near the p≈1.0 ceiling
  (diminishing returns: verified via direct testing that this is expected
  logistic-curve behaviour, not a bug -- a team already at p=0.987 gains only
  ~0.003 from a Lv.1 blessing). Known concrete consequence: the hydro-electro
  (Electro-Charged/Lunar-Charged) boon undervalues itself whenever the
  evaluated team already includes an active Lunar-Charged converter --
  `apply_blessing_state`'s Lunar-Charged exemption (Invariant 8) makes that
  boon's own Δp exactly `0.000` in the valuation regardless of the
  coefficient size, so it reads as a near-dead card in exactly those cases.
  This is a real interaction between a correct game-mechanic model (the
  exemption) and this known valuation limitation (reusing one team), not a
  bug in either piece alone -- reported to the user, not yet changed, pending
  a decision on priority. Two different, already-resolved undervaluation bugs
  (a flat `VIGOR_CRISIS_VALUE` that used to dominate the knapsack regardless
  of deficit size, and a lookahead that used to only sample the literal next
  act instead of prioritizing boss acts) are NOT this issue -- don't
  re-diagnose those from scratch if boon purchase rates look low again; check
  whether this dead-card interaction explains it first.

  **Confirmed and re-measured, round 5 (2026-08-10, N=300, production policy
  stack, now that generic boons are gone and the Lunar-Charged gate requires
  a converter plus backup):** across 48,520 shop panels, 12,130 (25.0%) drew
  a boon-kind slot; of those, 11,838 (97.6%) named this specific pair.
  That extreme skew isn't a draw-weight bug -- once Freeze and Superconduct/
  Stellar-Conduct both reach `reaction_max_level`, `economy._draw_boon_options`
  stops offering them at all, so for most of a run this pair is the ONLY
  boon left in the draw pool. Of 1,444 total boon purchases, 517 (35.8%,
  ~1.7/run) were this pair -- bought far less often than its near-total
  offer-dominance would suggest, i.e. most boon spending happens early while
  the other two reactions are still purchasable and winning the argmax.
  Direct Δp confirmation (`cache.evaluate`, real roster, act 7's "Warrior
  trio elites," a non-saturating `dps`-objective fight): a team fielding
  Flins (a converter) gets exactly `Δp=+0.0000` from leveling this boon,
  whether or not Aino/Ineffa are also fielded to make Lunar-Charged actually
  ACTIVE -- confirming the exemption in `apply_blessing_state` triggers on
  tag PRESENCE (any `LUNAR_CHARGE_TAG` member fielded), not on whether
  Lunar-Charged is actually active. This is a slightly wider dead zone than
  "only when Lunar-Charged is active" -- worth knowing, not a bug, and not
  changed this round per the task that requested this measurement. A team
  with hydro+electro presence and no `lunar_charge`-tagged member gets a
  real, nonzero `Δp=+0.0045` on the same fight (modest because that team is
  already near the p≈1.0 ceiling on this particular act -- the separate
  diminishing-returns effect described above). Any of these figures is a
  snapshot of this code state (see `docs/history.md` for the raw numbers and
  script) -- re-measure before trusting them across a future session's
  changes to the gate, the draw loop, or the roster.
- **Current per-run cost (2026-08-09, machine-specific snapshot -- see
  `docs/perf_scratch_2026-08-09.md` for the full profile-driven
  investigation, `docs/history.md` for the dated summary): ~591ms/run
  single-threaded, ~203ms/run (~4.9 runs/sec) with process parallelism on a
  6-physical-core machine**, down from ~1660ms/run before this pass (2.8x
  from sequential fixes, another ~2.9x from parallelism -- see Invariant 1).
  Both numbers will differ on a different machine (core count, single-core
  speed); re-measure rather than trusting a number written here, same
  caveat as `test_anchors.py`'s `N` below. Below the 10-50 runs/sec target
  this pass aimed for -- flagged, not chased further with numpy
  vectorization (a real option but a large rewrite that cuts against
  "keep the code readable"; deliberately deferred, see the task's own
  scoping).

  The single biggest lever was `LookaheadEconomyPolicy.recruit_value`'s team
  search: it used to re-run a full `C(POOL_SIZE, 4)` combinatorial re-search
  from scratch for every (recruit candidate × lookahead opponent) pair, even
  though `_base_teams_and_p` had *already* run almost the same search one
  line earlier for the pre-purchase roster -- profiled at ~63% of total
  batch runtime before the fix. `GreedyTeamPolicy`/`ThresholdTeamPolicy` now
  expose `rank_and_pool()`/`rank_extended()`/`_pick()`; `rank_extended()`
  reuses every team unaffected by the one new candidate and only evaluates
  the `C(POOL_SIZE-1, 3)` new teams that actually include them -- exact, not
  approximate (verified byte-identical vs. the old from-scratch path across
  60 real runs). This supersedes the "pre-filter candidates via
  `_quick_score`, trading precision for speed" option this section used to
  point at as the next lever -- turned out not to be needed, since the
  incremental version gets a comparable speedup without giving up any
  precision. Two smaller, unrelated wins landed in the same pass:
  `team_scores`/`apply_blessing_state`'s `explain` diagnostic hook used to
  build its log strings unconditionally even when `explain=None` (the hot
  path) -- `note()` is now lazy, only invoking its message thunk when
  actually collecting a trace; and `char_offense`/`char_sustain` (pure
  functions of a `Character`'s build fields alone) are now memoized by
  `id()`, since they were being recomputed millions of times against the
  same ~30-character roster.

  `LOOKAHEAD_ACTS` (how many remaining acts' pools get evaluated per
  candidate, boss-act-prioritized -- see `_lookahead_opponents`) is
  currently **3** (not 6 -- an earlier snapshot of this file was stale on
  this point; check `policies.py` before trusting either number, it's a
  live tuning knob). Tested directly at 6/3/2 on matched seeds (2026-08-09,
  N=150): purchase mix (which card kinds get bought) is stable across all
  three, but the timing/clear-rate picture didn't cleanly support lowering
  it further -- 6 is unambiguously ~35% more expensive than 3 (more
  opponents genuinely means more `cache.evaluate` work per candidate), but
  2 showed no timing win over 3 in this measurement (confounded by how far
  runs happened to progress in each arm) and clear rate wasn't monotonic in
  the value (consistent with sampling noise at N=150, not a real directional
  effect). Left at 3, not changed. See `docs/perf_scratch_2026-08-09.md` for
  the full numbers; re-test at a larger N before revisiting, since N=150
  wasn't quite large enough to fully rule out a real effect either way.

  `LookaheadEconomyPolicy`'s baseline team search (`_base_teams_and_p`) and
  `recruit_value`/`boon_value` themselves are memoized on the policy
  instance, each keyed by exactly what they actually read (fieldable roster
  by name, blessing/reaction state, which lookahead opponents are in play,
  `len(remaining_acts)`, and -- for `recruit_value` only -- total roster
  vigor); the policy instance already lives for a whole `simulate_many` batch
  (or, under parallelism, one worker's chunk of it -- see Invariant 1) and is
  never reused across a different roster/season. `_base_teams_and_p`'s
  cached value now also carries the ranked-team list and search pool behind
  each opponent's baseline pick, which is what `rank_extended()` above
  incrementally extends. This is exact memoization of a pure computation (no
  RNG touched, so CRN/Invariant 1 is unaffected), not an approximation.
  Cache hit rate is limited by design, not a tuning miss: recruiting is both
  the most common winning pick AND the thing that invalidates every one of
  these caches (a new active member changes the fieldable set), so the
  rounds that most need the speedup are also the ones the cache can't help
  most (see `docs/history.md` for the measured before/after).

  Roadmap item 10's leave-one-out arithmetic is now considerably more
  favorable: a 30-arm run at 1000 runs/arm (30,000 runs total) is roughly
  1.5-2 hours at ~5 runs/sec parallel throughput, not the ~10 hours an
  earlier snapshot of this file estimated -- still real, but the "use a
  cheap deterministic economy policy for the 30 arms" workaround the item
  describes is no longer as urgently necessary as it was; still worth doing
  if the exact number matters, just less load-bearing for feasibility now.

---

## Working style

- Read the per-act trace output (`format_traces`) when tuning. It is the only
  real validation channel — there is no ground truth for clear rates, so
  eyeballing whether the sim's team choices match the user's instincts is how
  bugs get found. Most bugs in this project so far were caught that way: a
  specific team/act combo looked wrong to the user, tracing the math back
  found the actual flawed assumption. The economy log block under each act
  (flowers, Blessing Level, reaction levels, and every card bought/skipped/
  rerolled) is the same kind of channel for the shop phase -- read it before
  trusting a clear-rate number that moved after an economy change.
- Before concluding a team choice looks wrong, check whether it was actually
  *chosen* or just what was left: `format_traces(..., show_selection=True)`
  (the default) prints each act's fieldable-pool size, how many distinct
  teams `GreedyTeamPolicy` actually searched, who was already exhausted, and
  the runner-up team's p alongside the selected one's -- a small gap there
  means it was close, availability (few fieldable, `forced=True`) means there
  was no real preference to have. `show_score_explain=True` additionally
  prints the full step-by-step multiplier decomposition (same `team_scores`/
  `apply_blessing_state` code path, not a forked copy) for both the selected
  and runner-up team, for when the compact summary doesn't settle it. Bear in
  mind `GreedyTeamPolicy` prunes its combinatorial search to the top
  `CANDIDATE_POOL` individuals by `_quick_score` before this is ever
  evaluated -- a team-composition-locked support (`buff_elements`,
  `cryo_res_shred`) can rank low individually and never enter the search at
  all regardless of merit; `_quick_score` gives such supports a flat boost
  (`QUICK_SCORE_SYNERGY_BOOST`) for exactly this reason, verified against the
  real roster (Chevreuse ranked #11, Citlali #19, just past `CANDIDATE_POOL`
  =10, before the boost).
- After any change to `engine.py`, `policies.py`, `simulate.py`, or
  `economy.py`, run `python test_anchors.py` and report the result. Expect it
  to take longer than it used to (see the performance note above) -- let it
  run rather than assuming a hang.
- When a change touches vigor supply or the economy's purchase prioritization,
  specifically check the whale anchor -- it's the fastest tell for a
  vigor-bankruptcy regression (Invariant 5), since a maxed roster failing
  near-total almost never means the fight scoring broke.
- Prefer editing tuning constants over adding new mechanisms. Most apparent
  model problems are calibration, not structure. When a new mechanism is
  genuinely warranted (e.g. reaction tiers, the no-dps offense penalty), keep
  it as a small, named, testable rule alongside the existing ones rather than
  a bespoke branch.
- Keep the code readable over clever. The user reads this code to understand
  the game, not just to run it.
- When a reported bug touches real game mechanics (reaction pairs, character
  kits, newly-released content), verify rather than assume — recent content
  especially may be past the assistant's knowledge cutoff.
