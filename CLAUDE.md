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
| `main.py` | CLI entry point. |
| `test_anchors.py` | Sanity anchors: the 4 aggregate clear-rate anchors (Invariant 6) plus a growing set of direct mechanism-level checks (e.g. `lunar_charge_gate_ok`, `quick_score_synergy_boost_ok`) for specific scoring rules that are easy to silently regress. Must pass after every change. |
| `data/season.json` | Hand-edited season config (elements, opening cast, per-act opponent pools). Rebuilt from the game's own season-announcement page when a new season starts; numeric balance fields (`enemy_level`, `total_hp`, tags) are still hand-calibrated estimates, since the game doesn't publish the sim's internal units. |
| `data/roster.json` | Hand-edited character roster with builds. |

Run: `python main.py [n_runs] [greedy|threshold]`
Check: `python test_anchors.py`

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
  `"self_heal"`, `"cryo_res_shred"` -- `Character`'s docstring in
  `models.py` splits the two lists explicitly; check it (not this doc, which
  can drift) for the current ground truth before assuming something is or
  isn't read.
- Whether opponent/challenge tags need to be richer than the current set --
  `wants_freeze` / `wants_electro_charged` (soft bonus) / `requires_freeze` /
  `requires_overload` / `wants_lunar_charged` (hard gate, Invariant 8) /
  `aerial` / `aerial_hydro` / `shielded_pyro` / `heavy_pressure` / `grouped` /
  `hp_drain` -- e.g. an explicit "wants Stellar-Conduct" soft tag for
  bosses, mirroring `wants_freeze`, rather than relying purely on the
  always-on `STRONG_REACTION_PAIRS` bonus. (Knuckle Duckle's
  `wants_lunar_charged` closes exactly this gap for one specific boss; the
  general question remains open for other reactions/bosses.)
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
