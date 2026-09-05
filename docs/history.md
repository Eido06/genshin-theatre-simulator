# Project history

This file holds the *why* behind `CLAUDE.md`'s rules: investigation
write-ups, dead ends, superseded figures, and corrections. `CLAUDE.md` should
only ever state the current rule and, where useful, a pointer here (`see
docs/history.md`) — it should never carry the narrative of how a rule was
found or what it replaced.

**Convention for future sessions:** append a new dated entry under "Session
log" below when you investigate something, measure something, fix a bug in a
non-obvious mechanism, or overturn a previous assumption. Use today's date
(`YYYY-MM-DD`) and a short title. State what you did, what you found, and
what changed as a result. Then update `CLAUDE.md` with only the resulting
rule — the conclusion, not the investigation — and a `docs/history.md`
pointer if it's the kind of thing a future session might want the full story
for. Entries here are append-only; don't rewrite past entries, add a new one
that supersedes/corrects an old one (and say so).

The "Backfilled from the pre-split CLAUDE.md" section below is the project's
history prior to this file's creation, carried over verbatim (grouped by the
`CLAUDE.md` section it explains) when `CLAUDE.md` was split into a lean
current-rules document plus this history file. It uses the project's earlier
"Round N (RX/PX)" numbering rather than dates, since that's how it was
originally recorded.

---

## Session log

### 2026-08-09 — Split CLAUDE.md into current rules + history

`CLAUDE.md` had grown to ~930 lines, a meaningful fraction of it
round-numbered investigation narrative and superseded figures rather than
operating rules a session needs to avoid a mistake. Split it into a lean
`CLAUDE.md` (rules only, ~650 lines) and this file (narrative + provenance).
Also folded in `docs/unfiled-notes.md` (dead ends, confirmed non-issues,
measurements, and flagged items an earlier session had jotted down but never
merged into `CLAUDE.md`) and deleted that file — its content lives under
"Backfilled from the pre-split CLAUDE.md" / "From docs/unfiled-notes.md"
below. No code changed; `python test_anchors.py` was run once at the end to
confirm the anchors are untouched.

One conflict surfaced during the merge and was **not** silently resolved,
per the task's instruction — see "Unresolved conflict" at the bottom of this
file.

---

### 2026-08-09 — Performance pass: profile, incremental search, parallelism, and a real determinism bug found along the way

Task: the sim had slowed to ~1.66s/run, which had quietly forced the anchor
scenarios down to N=35 (from the documented N=300) just to keep
`test_anchors.py` runnable — Invariant 6 says the anchors are the spec, so a
weakened test suite was a real problem, not just an inconvenience. Full
raw numbers, benchmarks, and intermediate measurements for everything below
live in `docs/perf_scratch_2026-08-09.md` (kept as permanent provenance,
not deleted after use, since this entry summarizes it rather than
reproducing it in full).

**Step 0 — profile first.** `cProfile` on a 20-run batch (N kept small only
to bound the profiler's own overhead) showed the task brief's hypothesis
ordering didn't match reality: `LookaheadEconomyPolicy.recruit_value` (via
`_team_p`'s from-scratch `team_policy.select` re-search per candidate ×
lookahead opponent) was ~63% of total runtime on its own — bigger than the
"C(n,4) team enumeration" and "apply_blessing_state" items the brief
flagged individually, because recruit_value's re-search *is* a fresh C(n,4)
enumeration, done many times per shop panel. Reordered the plan
accordingly: fix the incremental search (task's Step 2) before parallelism
(Step 1), since parallelism only divides whatever sequential cost remains.
Also found, purely from the profile shape (not hypothesized in the task),
that `team_scores`/`apply_blessing_state`'s `note()` diagnostic-string
helper was building its messages unconditionally even when `explain=None`
(the hot path) — Python evaluates call arguments eagerly, so `note(f"...")`
paid for the f-string and a `reaction_display_name()` call every time,
discarded unread. Made `note()` lazy (takes a zero-arg callable, only
invoked when actually collecting a trace) — pure win, ~25% off the profiled
time, zero behavior change (same anchor numbers before/after, as required
for a change that shouldn't affect any decision).

**Step 2 — incremental team search.** Implemented `_rank_extended` in
`policies.py`: given a ranking already computed for a fieldable pool
(`GreedyTeamPolicy`/`ThresholdTeamPolicy.rank_and_pool()`), extending it by
one candidate reuses every team unaffected by the addition and only
evaluates the new candidate-inclusive teams — exact, not approximate (the
pool either doesn't change at all, in which case the old ranking is
untouched, or gains the candidate and evicts exactly one member, in which
case only that member's teams need dropping and the candidate's own new
combinations need adding). Verified exact by running the same 60 seeds
through the old and new code paths (`OldStyleGreedy` subclass with
`rank_extended` hidden, forcing the fallback) and diffing every `RunResult`
field: exact match. Two bugs surfaced and got fixed in the same pass,
found by re-profiling after the "working" version and seeing costs that
didn't add up:
- The first working version used plain `in`/`==` for pool-membership
  checks. `Character` is a non-frozen `@dataclass` (`eq=True` default), so
  its generated `__eq__` builds and compares ~15-field tuples from both
  operands — expensive even though the comparison logically short-circuits
  on the first differing field (`name`), because both tuples have to be
  fully materialized first. Switched to `id()`-based identity checks
  (matching the existing `_gate_scarcity_cost` convention) — correct here
  since every `Character` compared in this codepath already comes from the
  same single roster.
- `char_offense`/`char_sustain` (`engine.py`) were being recomputed from
  scratch on every one of ~1.1M calls against a ~30-character roster, for
  functions that are pure given a `Character`'s build fields alone (verified
  no mutation ever happens after a Character enters a batch — the only
  mutation site, `test_anchors.py`'s `whale()`/`scuffed()`, mutates a fresh
  `deepcopy()` before any scoring touches it). Memoized by `id(c)`, storing
  `(c, value)` tuples so the cache itself holds a strong reference — this
  makes `id()` reuse structurally impossible without a second "keepalive"
  structure, since an object the cache references can never be garbage
  collected.

Combined Step 2 result: 1215.6ms/run → 591.3ms/run (serial), on top of the
note() fix's own ~27% (so ~1660ms → ~591ms/run overall, 2.8x).

**Step 1 — process parallelism.** `simulate_many` gained an `n_workers`
param (`None` = auto via `os.cpu_count()`, gated by `MIN_RUNS_FOR_PARALLEL`
so small batches skip pool-startup cost; `1` forces the old serial loop,
kept fully intact as its own path). Splits `range(n_runs)` into contiguous
per-worker chunks (`_chunk_ranges`/`_run_chunk`); each worker gets its own
fresh `ScoreCache`. Progress relayed through a `multiprocessing.Manager`
queue, not a plain `multiprocessing.Queue` — the latter can't be passed as
a `ProcessPoolExecutor.submit()` argument on spawn-based platforms
(confirmed by hitting it directly: `RuntimeError: Queue objects should
only be shared between processes through inheritance` — Windows always
uses spawn, no `fork()`). `_paired_batch` (backing `compare_arcana_policies`
/`compare_opponent_policies`) reuses the same driver.

Measured on this machine (Intel i7-8750H, 6 physical / 12 logical cores):
6 and 12 workers perform identically (~203ms/run at N=300 either way) —
confirms the 6-physical-core ceiling; hyperthreading adds nothing for this
branchy, CPU-bound pure-Python workload. ~2.9x parallel speedup (48% of
theoretical 6x linear scaling — the shortfall matches the documented cost
of every worker cold-starting its own cache rather than sharing one).
Combined with Step 2: **1660ms/run → ~203ms/run, 8.2x overall, ~4.9
runs/sec** on this machine — real, but short of the 10-50 runs/sec target;
reported as a shortfall rather than reached for numpy vectorization, per
the task's own scoping (a large rewrite trading "keep the code readable"
for a speed class this machine's core count can't fully realize anyway).

**The determinism check found a real, pre-existing bug — the most
significant finding of this session.** The task explicitly asked to
"verify determinism explicitly: same base_seed, serial vs parallel,
identical aggregate output" before trusting the parallel path. First
attempt found genuine mismatches, not float noise: run 17 of a 60-run
batch diverged completely between `n_workers=1` and `n_workers=4` (
different `cleared`, `acts_cleared`, `arcanas_cleared` — a fully different
trajectory), and several other runs disagreed on `boss_stats`'s winning
teams. Chased this through three wrong hypotheses (hash-seed randomization
— ruled out by reproducing the *same* standalone run three times under
three different hash seeds and getting identical results; a bug in
`_rank_extended` itself — ruled out by unit-testing it directly against a
from-scratch recomputation across 13 candidates, zero mismatches; stale
`_base_teams_and_p` cache entries — real and confirmed via direct
instrumentation, 6 mismatches found in 2353 real cache-hit comparisons, but
turned out not to be the mechanism behind run 17 specifically) before
finding the actual cause: `team_scores()`'s `carry_element` was picked via
`next((c.element for c in team if c.role == "dps"), None)` — whichever
dps-role character happened to come first in the *team tuple's own
iteration order*. For a team with 2+ dps-role characters (confirmed
directly: all 24 permutations of one specific 4-character team against
"Knuckle Duckle" produced exactly two distinct offense values, split
cleanly by whether Flins or Arlecchino came first), this makes
`team_scores()` NOT actually order-invariant — but `ScoreCache._base()`
caches by `tuple(sorted(c.name for c in team))`, which correctly treats
every ordering as "the same team" for caching purposes. Whichever ordering
happened to reach the cache first silently won for every future query of
that team+opponent, for the rest of the batch, regardless of what order
later callers presented the same 4 characters in.

This bug predates every change in this session — it's not something Step 1
or Step 2 introduced, it was latent in the codebase for as long as
`ScoreCache` has existed (for any team with 2+ `dps`-role members against a
`carry_element`-sensitive opponent tag — the hard-gate/`wants_*` mechanics,
`STRONG_REACTION_PAIRS`/`UNHELPFUL_REACTION_PAIRS`). It never surfaced
before because nobody had directly compared two executions of the same
`run_index` for bit-for-bit agreement — exactly what the determinism check
exists to do, and exactly why the task asked for it before trusting
parallelism's output.

**Fix** (`engine.py`, `team_scores`): `carry_element` now comes from
`dps_by_strength[0]` — the same char_offense-ranked ordering
`weak_extra_dps` (a few lines above) already computes to decide who gets
docked as the weaker extra dps. Makes the two pieces of logic consistent
(the character *not* docked is now also, correctly, the one whose element
determines reaction synergy) and makes `team_scores` fully order-independent
— verified directly, all 24 permutations of the failing team now give the
exact same value. `python test_anchors.py` gives identical numbers to every
prior stage at N=35 (the bug needs a specific team shape to trigger, rare
enough not to move the aggregate anchors at that N — exactly the kind of
regression Invariant 6 already notes the rails-sitting whale/scuffed
anchors can't catch). Added `test_anchors.parallel_determinism_ok` as a
**permanent** anchor (not a one-off check) specifically because this class
of bug could recur elsewhere and nothing else in the suite verifies
`team_scores`'s order-independence.

After the fix, re-ran the determinism check: `boss_stats` and every
discrete `RunResult` field matched exactly across 60 runs. The only
remaining difference was `final_act_best_p` (a continuous, purely
diagnostic field, never read for any decision) differing by ~1e-10 to
1e-13 in 5/60 runs — directly checked (reproducing each parallel worker's
actual chunk-relative history) that the SAME team achieves the max in
every one of those 5 cases, confirming IEEE754 rounding noise from some
operation-order difference, not a decision divergence, and left alone
(roughly at float64's own precision limit; the anchor tolerates it with a
1e-6 epsilon rather than exact equality on that one field).

**Step 3 — `LOOKAHEAD_ACTS` sensitivity.** Current value is 3, not 6 (an
earlier `CLAUDE.md` snapshot — "grown 1 → 2 → 6" — was already stale before
this session; its own caveat to check the live value was correct to
include). Tested 6/3/2 on matched seeds, N=150: purchase mix (which card
kinds get bought) is stable across all three — the task's stated criterion
for "safe to lower." But timing didn't cooperate: 6 is unambiguously ~35%
more expensive than 3 (more opponents genuinely means more
`cache.evaluate` work), but 2 showed no timing win over 3, confounded by
`avg_acts_cleared` differing across arms (runs that survive further trigger
more shop phases regardless of the setting). Clear rate also wasn't
monotonic in the value (73.3% at 3, 80.0% at 2, 76.0% at 6) — reads as
noise at N=150, not a real effect either direction. Plausible explanation
for the mismatch with the task's own hypothesis: that hypothesis predates
Step 2 — before the incremental search, extra lookahead opponents meant
full from-scratch re-searches (linear-ish cost scaling); after it, the
marginal cost of one more opponent is much smaller, so `LOOKAHEAD_ACTS`
matters less for performance than it used to. Left at 3 — no evidence
strong enough to justify moving a game-balance-relevant tuning knob.

**Step 4 — realistic anchor vs `main.py`, matched N.** Ran both at N=300
with the same `base_seed` (both default to the identical policy stack):
70.0% both, avg_acts_cleared 9.38/10 both — **exact match**, settling
Invariant 6's long-pending check. Since both draw from the same seed under
CRN, this isn't "agreement within noise," it's the literal same
computation — exact agreement is the correct expectation once N is
matched, not merely a hoped-for outcome. The previously-cited 68.6%
(anchor) vs 86.7% (`main.py`) gap was N=35 vs N=15 — too small on either
side to mean anything, which is itself the lesson: never compare
clear-rate snapshots at mismatched N.

**Finished by:** restoring `test_anchors.py`'s `N` to 300 (confirmed
passing, `avg_acts_cleared` reported per Invariant 6's non-saturating
signal: whale 10.00/10, realistic 9.38/10, scuffed 0.02/10) and updating
`CLAUDE.md` with only the resulting rules (Invariant 1's parallelism
determinism guarantee, the "Known open questions" performance paragraph
rewritten with current figures, the multi-DPS section's pointer to the
`carry_element` fix, Roadmap item 10's revised time estimate) — this entry
carries the narrative and full numbers.

---

### 2026-08-10 — Three reporting problems: paired-comparison overconfidence, survival-trace false alarms, and a re-measured boon dead-card rate

Task: fix places where the sim's *reporting* was more confident than the
underlying data — not model bugs, but ways the output could mislead a
reader (including a future session) into trusting a number more than it
deserved.

**1. Paired comparisons reported a confident null when they had no
information.** The most recent arcana A/B printed `z=+0.00` at `n=15` with
`avg arcanas cleared: 0.40/2` printed right next to it — meaning only ~3-6
of those 15 pairs had actually attempted a challenge at all. The other 9-12
pairs are byte-identical between arms by construction under CRN (same seed,
same policy decision every act), so they carry zero information about which
arm is better, yet the old `_paired_clear_summary` folded them into
`mean_diff`/`z_score`'s denominator anyway. Fix: `_paired_clear_summary` now
takes a required `diverged(a, b) -> bool` callback and reports `n_diverged`
— the count of run indices where the two arms actually made a different
decision — as the real sample size, separate from `n`. For
`compare_arcana_policies`, divergence is `a.arcana_attempted or
b.arcana_attempted` (since the baseline arm, `NeverArcanaPolicy`, never
attempts by construction). For `compare_opponent_policies`, divergence
needed a new signal: `RunResult.opponent_choices`, a cheap always-populated
tuple of the opponent actually fought each main act (no extra RNG —
`opponent.name` was already computed; confirmed `RandomOpponentPolicy.choose`
doesn't consume RNG either, so this can't be confused with the arms merely
drifting out of RNG sync). `z_score` itself changed too: it's now McNemar's
test computed directly from discordant OUTCOME pairs (`only_a`/`only_b`
counts, already being tracked) rather than a paired-t over all `n` runs —
algebraically these two formulations coincide when `mean_diff≈0`, but the
old version silently returned a bare `0.0` on zero discordant pairs (division
guard), which reads as "confirmed no effect" rather than "no data";
`z_score` is now `None` in that case, and every caller (`format_paired_
comparison`, `test_anchors.py`'s scouting-anchor fail check) was updated to
treat `None` as "can't conclude," not a pass. `format_paired_comparison`
also now prints `n_diverged` explicitly and appends an explicit low-power
warning when `n_diverged / n < 0.3` (`LOW_DIVERGENCE_WARN_FRAC` in
`analytics.py`) — the report should never again require the reader to
notice a separate line (`avg arcanas cleared`) to realize a comparison was
underpowered. `test_anchors.py`'s `parallel_determinism_ok` exact-field list
gained `opponent_choices` too, since it's cheap and deterministic and the
check already aims to cover every `RunResult` field.

**2. Investigated whether `BestOddsOpponentPolicy` does anything, per
Invariant 6's two prior negative point estimates (z=-0.18 at N=400,
z=-0.58 later).** Wrote a throwaway instrumentation script (subclassing
`BestOddsOpponentPolicy`, recording `max(p)-min(p)` per scouted decision —
kept in the session's scratchpad, not merged into the codebase, since it's
a one-off measurement, not a permanent feature) and ran it over a 500-run
batch. Findings, in full:
  - 4,939 total opponent decisions; 1,971 (40%) were single-candidate —
    `draw_opponents` had nothing to choose between at all.
  - Of the 2,968 multi-candidate decisions: mean spread 0.0057, median
    **0.0000**, stdev 0.0296. Percentiles: p50=0.0000, p75=0.0036,
    p90=0.0115, p95=0.0159, p99=0.1037, max=0.6988. 88.0% under 0.01 spread,
    98.5% under 0.05.
  - By act (multi-candidate draws only — acts 3/6/8/10 never appear here at
    all, see below): act 1 n=502 mean=0.0000 max=0.0000; act 2 n=502
    mean=0.0000 max=0.0167; act 4 n=494 mean=0.0009 max=0.0189; act 5 n=490
    mean=0.0014 max=0.0192; act 7 n=490 mean=0.0059 max=0.0191; act 9 n=490
    mean=0.0265 max=0.6988 (by far the largest real signal in the season).
  - Cross-checked against `data/season.json` directly: acts 3, 6, 8, 10 (all
    4 boss acts) have exactly **one** opponent in their pool each — that's
    why they never show up in the multi-candidate table; `draw_opponents`
    literally cannot present a choice there. The 6 non-boss acts all have a
    3-opponent pool sampled down to `cfg.opponent_choices=2`.
  - Mean candidates per decision: 1.60 (of a configured `cfg.opponent_choices
    =2`), consistent with the 40% single-candidate rate above.

  Conclusion: there is very little for ANY opponent-choosing policy to
  extract from this season's pools as currently calibrated, and what little
  exists is concentrated almost entirely in one act (9) plus a smaller
  amount in act 7 — every boss act offers zero real choice by construction.
  This points squarely at `data/season.json`'s hand-calibrated `enemy_level`/
  `total_hp`/`tags` (already flagged as estimates in `CLAUDE.md`), not a bug
  in `BestOddsOpponentPolicy`. It also explains why the scouting anchor's
  `z_score` stays indistinguishable from zero even though a fresh, separately
  measured `n_diverged` came out surprisingly high (285/300 runs — see
  above): under a strict `>` comparison, even a floating-point-noise-sized
  `p` gap flips which candidate "wins," so most runs DO diverge in decision
  at least once across 10 acts, but the typical divergence represents a
  negligible difficulty gap, which is exactly what the near-zero spread
  distribution predicts. Per the task's explicit instruction, pools and
  policy were left unchanged this round — recalibrating `data/season.json`
  for more opponent-difficulty variety (if that's even desirable relative to
  the real game) is a separate decision.

**3. Survival-fight trace lines reliably looked like scoring bugs.** Two
real act-4 trace lines from a past batch: `p=0.60 off=5.33 sus=1.06` next to
`p=0.98 off=2.66 sus=1.53` — higher printed offense, much lower `p`, on a
`objective=="survival"` fight where Invariant 3 already caps offense's
contribution via `SURVIVAL_OFFENSE_FLOOR`/`SURVIVAL_OFFENSE_FULL_AT`. Correct
behavior, misleading trace. Fix: `engine._resolve_probability` now returns a
5th value, `off_credit` — the actual capped multiplier used in the survival
ratio (`None` on a non-survival fight, where `off_ratio` is used directly,
uncapped). Threaded through `win_probability`, `ScoreCache.evaluate`
(straight passthrough), and `ScoreCache.explain` (appended AFTER the
existing `explain` list, not before it, so `cache.explain(...)[4]`'s
existing callers keep resolving to the explain list unchanged).
`simulate.ActTrace` gained an `off_credit: float | None = None` field,
populated at both call sites that build a trace entry (the main per-act
fight and the Arcana Challenge fight — Arcana Challenges default to
`objective="survival"` too, so they needed this exactly as much as main
acts). `analytics.format_traces` now prints `off=X->cap(Y)` on a survival
fight instead of the bare ratio.

**4. Re-measured the boon dead-card rate (Known open questions in
`CLAUDE.md` explicitly flagged the old figures as stale, from before generic
boons were removed and before the Lunar-Charged gate required backup).**
N=300, full production policy stack (`GreedyTeamPolicy`/`RoleGapRecruitPolicy`/
`BestOddsOpponentPolicy`/`LookaheadEconomyPolicy`/`VigorAwareArcanaPolicy`),
measured two ways:
  - Offer/buy rate: monkeypatched `economy.draw_event_slot`/
    `economy.apply_purchase` for the duration of the measurement script only
    (read-only counters, restored after — not a codebase change) since
    `run_shop_phase` resolves both names as module globals at call time, so
    patching the module attribute is sufficient. Across 48,520 shop panels:
    12,130 (25.0%) drew a boon-kind slot; 11,838 of those (97.6%!) named the
    Electro-Charged/Lunar-Charged pair specifically. That skew isn't a
    draw-weight bug — `economy._draw_boon_options` stops offering a reaction
    once it hits `reaction_max_level`, and Freeze/Superconduct get bought
    out early (matching the single-run anecdote in the task brief: "Freeze
    and Superconduct both reached L4, Electro-Charged/Lunar-Charged stayed
    at L0"), so for most of a run this pair is the ONLY boon left in the
    pool. Of 1,444 total boon purchases, 517 (35.8%, ~1.7/run) were this
    pair — bought far less than its near-total offer-dominance would
    suggest, meaning the earlier single-run anecdote ("stayed at L0 the
    entire run") isn't the typical case; most runs do buy 1-2 levels of it,
    just much less readily than the other two reactions.
  - Direct Δp confirmation: `cache.evaluate` against a real, non-saturating
    `dps`-objective fight (act 7's "Warrior trio elites" — act 1/2 were
    tried first and rejected, both already at p≈1.0 for this roster, which
    would have hidden the effect behind ceiling saturation same as the
    existing diminishing-returns note warns about). A team fielding Flins
    (a converter) gets **exactly `Δp=+0.0000`** whether or not Aino/Ineffa
    are also present to make Lunar-Charged actually active — confirming
    `apply_blessing_state`'s exemption checks tag PRESENCE (any
    `LUNAR_CHARGE_TAG` member on the fielded team), not whether Lunar-Charged
    is actually triggering. That's a slightly wider dead zone than the
    `CLAUDE.md` wording ("whenever the evaluated team already includes an
    ACTIVE Lunar-Charged converter") implied — worth flagging, not a bug,
    and per the task's explicit instruction, not changed this round. A team
    with hydro+electro presence and no `lunar_charge`-tagged member gets a
    real `Δp=+0.0045` on the same fight — small in absolute terms only
    because that particular team is already near the p≈1.0 ceiling on this
    act (the separate, already-documented diminishing-returns effect), not
    because the mechanism is broken.

**Finished by:** updating `CLAUDE.md` — Invariant 3 (the `off_credit` trace
fix), Invariant 6 (both the `n_diverged`/McNemar rule and the opponent-spread
finding, replacing the old "z=-0.18"/"z=-0.58 point estimates with no
explanation" framing), and the boon dead-card paragraph under "Known open
questions" (replaced the stale-figures disclaimer with the numbers above).
`python test_anchors.py` passes: whale 100.0%, realistic 77.3%, scuffed
0.0%, scouting anchor n_diverged=285/300 z=-1.18 (not a fail). The realistic
clear rate moved from the 70.0% figure `CLAUDE.md` cited from 2026-08-09 to
77.3% at the same N=300 — none of this session's changes touch any scoring
math (`off_credit`/`opponent_choices` are both purely-additive reporting
fields), so this reflects roster/season data drift across sessions, not a
regression; flagged here rather than silently updating the Invariant 6
"exact match" figure, since that section's own point is that these numbers
are snapshots to re-measure, not to trust across a gap.

### 2026-08-10 — Paired-comparison significance was judged by the wrong denominator, and it was hiding a real arcana finding

Task: a paired arcana A/B (500 runs) was printing the round-5
`LOW_DIVERGENCE_WARN_FRAC` warning ("only 52/500 runs (10%) made a different
decision... treat as inconclusive") on a result that was in fact decisive:
11 discordant pairs, every single one favouring `without_arcana`. The exact
two-sided binomial p-value on an 11-0 split is ≈0.001 — about as clean a
paired signal as this project produces — but the warning fires off
`n_diverged / n`, which has nothing to do with how lopsided the discordant
split actually is.

**Root cause:** the round-5 fix (see the entry above) correctly identified
that `n` (all runs) was the wrong denominator for `mean_diff`/`z_score` and
introduced `n_diverged` (decision-level divergence) to replace it — but then
reused that same `n_diverged / n` fraction as the significance-warning
signal too. `n_diverged` is scope (how much of the batch this decision ever
touched), not power. Power lives in `n_discordant` (outcome-level
divergence, a subset of `n_diverged`) and how lopsided it is. A 500-run batch
where `n_diverged` is a small fraction of `n` can still contain an
overwhelmingly one-sided, highly significant discordant split; conversely a
large `n_diverged` with a near-50/50 discordant split is genuinely
inconclusive. The fraction-of-n_diverged heuristic could not distinguish
these.

**Fix:** `simulate._exact_mcnemar_p(only_a, only_b)` computes the exact
two-sided binomial p-value on the discordant pairs directly (no scipy
dependency — `math.comb`, summing the tail at least as extreme as the
observed split, doubled). `_paired_clear_summary` now returns `p_value`
alongside the existing `z_score` (kept — the normal approximation is cheap
and still roughly agrees at these counts, but the exact test is what
`analytics.SIGNIFICANCE_ALPHA` (0.05) is actually judged against).
`format_paired_comparison` drops `LOW_DIVERGENCE_WARN_FRAC` entirely, prints
`p=` next to `z=` on the mean-diff line, adds a conditional-effect line ("of
the N diverged runs, M (X%) changed the outcome") ahead of it — the batch-
diluted `mean_diff` averages the effect across every run including the ones
where nothing happened, which is exactly the number that made an 11-0
result read as `-0.022`/"tiny" — and warns only when `p_value >=
SIGNIFICANCE_ALPHA` (or there are zero discordant pairs at all, still
reported as "no information," never a confirmed null). New anchor
`test_anchors.paired_comparison_significance_ok`: builds two synthetic
paired batches with the same `n_discordant`/`n_diverged` (11) but different
splits — unanimous 0-vs-11 must NOT print the warning, 5-vs-6 at the same
counts must — so this specific class of regression (a future change
reintroducing a denominator that can't tell lopsided from balanced) fails
loudly. `test_anchors.py`'s existing `SCOUTING_Z_FAIL_THRESHOLD` path was
re-checked and needed no change — it already tests `z_score` with `None`
treated as "can't conclude," and `z_score`'s own computation didn't change.

**The finding underneath, re-measured correctly:** confirmed via
`compare_arcana_policies` (N=500, current roster/season, production policy
stack) that attempting Arcana Challenges is a net negative for clear rate,
though live numbers came out somewhat less extreme than the illustrative
figures that motivated this task (roster/season drift since those were
written, same caveat as every other snapshot number in this file — re-measure
before trusting either): 65/500 decisions diverged, 17 discordant (3
`only_with_arcana`, 14 `only_without_arcana`), z=-2.67, **exact p=0.0127** —
statistically significant at α=0.05, and NOT the zero-counterexample result
originally described (3 runs were only saved BY attempting). Net effect
still real and still negative, just noisier than the single measurement that
prompted the investigation.

**Modelling question this raised, asked and answered:** `ArcanaChallenge`
(`models.py`) carries no reward fields, and the run loop's arcana-handling
block (`simulate.py`, inside the main act loop) only decrements vigor and
updates `cleared_arcana`/`arcanas_cleared` — no flowers, no Blessing Level,
no vigor restore, no recruit. Asked the user whether this is accurate to the
real game or an incomplete model. **Confirmed (a): accurate — Arcana
Challenges genuinely grant nothing that feeds back into clearing the main 10
acts within this sim's scope** (their real reward is end-of-run
currency/materials, outside what a clear-rate simulator tracks). Consequence:
arcana are a pure-cost, zero-in-run-benefit optional side activity by
construction, and the sim's clear-rate objective and a real player's
"complete both arcana" objective are different goals — `VigorAwareArcanaPolicy`
should be judged on "attempts only when marginal clear-rate cost is ~zero,"
which the 3-vs-14 split shows it is currently NOT reliably doing (it's
attempting into clear-rate-costing situations noticeably more often than it's
finding genuinely free ones). **Not fixed this round** — flagged as a
policy-fix follow-up (see the separate act-10-endgame task, which diagnoses
`VigorAwareArcanaPolicy`'s vigor-sufficiency check as counting fieldable
bodies rather than the strength of team those bodies can actually form),
per the task's explicit instruction to resolve the modelling question before
touching the policy, not bundle the two.

**Finished by:** updating `CLAUDE.md` Invariant 6 with the corrected
significance rule (discordant count + exact p-value, not `n_diverged/n`),
alongside the existing pair-by-run-index lesson. `python test_anchors.py`
passes: whale 100.0%, realistic 77.3%, scuffed 0.0%, scouting anchor
n_diverged=285/300 z=-1.18 (not a fail), new
`paired_comparison_significance_ok` anchor passes.

### 2026-08-10 — The economy policy was blind to the only act that decides runs

Task: a 2000-run batch showed act 10 (Perpetual Mechanical Array) accounting
for 139/159 failures (87%) in the evidence that motivated this task, and the
act-10 outcome correlation (added in an earlier round) explained why:
`best_team_p` (r≈+0.65) dominates `blessing_level` (r≈+0.14) — the strength
of the best team the roster can still field at the end is what decides the
run, not how much Blessing Level got bought. `LookaheadEconomyPolicy`'s
`VIGOR_CRISIS_VALUE` override only fires on a projected vigor *deficit* — a
point count of bodies against remaining deployments — and a traced run
showed exactly the gap that metric can't see: 8 fieldable characters at act
10, comfortably above the 4 needed, and a 8% win chance anyway, because those
8 couldn't form a real team against that specific matchup.

**Investigation before building anything:** instrumented `plan()` directly
(temporary debug prints on `recruit_value`/`boon_value`, removed before this
was finished) and re-traced the exact run cited in the task brief
(`base_seed=1234`, run_index=0). Confirmed the mechanism: `_lookahead_opponents`
(boss-prioritized, truncated to `LOOKAHEAD_ACTS`) already happened to include
act 10 the whole season, since this season's 4 boss acts exactly fill
`LOOKAHEAD_ACTS=4` — so the *general* per-act-averaged term was already
pricing recruits against act 10, just diluted by `1/len(opponents)` against
2-4 other, already-comfortable lookahead acts, and further diluted by
`recruit_value`'s own `Δp==0` reads whenever a candidate didn't crack the
quick_score-pruned top-10 search pool. Tested whether pool-pruning was the
real culprit by recomputing the exact same late-game panels at pool sizes 10
vs. 16 vs. unpruned: **it wasn't** — for this run's specific late-game
recruit offers (Mona, Beidou, Neuvillette), the marginal Δp on the final-act
matchup was exactly `0.0000` even fully unpruned. Their true ceiling was
zero; the standard search wasn't hiding a real improvement. The actual story
was upstream: by the act-8/act-9 breaks, every strong roster member
(Arlecchino, Kuki Shinobu, Kazuha, Ganyu, Columbina, Chevreuse, Ineffa,
Xingqiu...) was already vigor-exhausted from comfortably winning acts 1-7 —
the "overkill vs. comfort threshold" pattern `docs/history.md` already
measured once (3.81x at Act 1, tapering to 0.71x — *under* threshold — at
Act 10). This narrowed the fix to what economy *can* actually do: reweight
purchases toward final-act strength specifically (recruits mostly, but boons
too when they genuinely help), undiluted and weighted by proximity to the
end, rather than trying to widen the search (measured and ruled out) or
reach into fielding decisions (explicitly out of scope — see below).

**Fix:** `policies.projected_final_act_p(fieldable, remaining_acts,
team_policy, cache, blessing_level=None, reaction_levels=None)` — a new
shared helper, the best achievable team's win probability at the season's
*literal* final act (`_final_act_opponent`: the act with the highest
`.index` among what's left, not the general boss-prioritized
`_lookahead_opponents` window, which could push the real final act out of
view in a season with more boss acts than `LOOKAHEAD_ACTS` — this season's 4
happen to exactly fill it, coincidentally, not structurally). Wired into two
places:
- `LookaheadEconomyPolicy.plan()`: `final_act_recruit_delta`/
  `final_act_boon_delta` add `FINAL_ACT_WEIGHT * final_proximity * Δp` on
  top of (never instead of) the existing per-act-averaged term and the
  vigor-crisis override. `final_proximity` (`min(1,
  FINAL_ACT_PROXIMITY_ACTS / n_remaining)`) is exactly 0 more than
  `FINAL_ACT_PROXIMITY_ACTS=3` acts from the end — both the value AND the
  extra search are skipped early-game, not just damped, since the
  currently-fieldable-roster proxy reads artificially strong before it's
  been vigor-depleted by the intervening acts. Reuses
  `_base_teams_and_p`/`rank_extended` (the existing incremental-search
  machinery) rather than a fresh combinatorial search per candidate — when
  the final act is already inside the general lookahead window (true all
  season here), its baseline is read directly off the already-computed
  `base_teams`/`base_p`/`base_ranked`/`base_pool` by matching opponent
  identity, falling back to one dedicated single-opponent
  `_base_teams_and_p` call (its own memoized cache entry, keyed on the
  1-element opponents tuple) only if it isn't.
- `VigorAwareArcanaPolicy.decide()`: one more gate, alongside (not
  replacing) the existing vigor-margin/fieldable-buffer checks — decline
  whenever fielding this specific challenge team would drop
  `projected_final_act_p` by more than `FINAL_ACT_ARCANA_MAX_DROP` (0.02).
  This is the direct answer to the open question the 2026-08-10 arcana
  investigation (above) left unresolved: "will spending 4 vigor here hurt me
  later" needed exactly this metric, not a body count.

**Validated (2000-run matched-seed batch, `base_seed=1234`, production
policy stack, before vs. after — "before" reproduced by temporarily setting
`FINAL_ACT_PROXIMITY_ACTS=0`/`FINAL_ACT_ARCANA_MAX_DROP=1.0`, run, then
reverted, rather than a git diff, since this project isn't under version
control):**

```
                        before      after
act-10 failures         398         351     (92.6% -> 89.8% of all failures)
total failures           430         391
clear rate              78.5%       80.5%
avg acts cleared        9.689       9.685
final_act_best_p mean   0.6035      0.6331
final_act_best_p median 0.6445      0.7172
frac best_p < 0.5       40.4%       36.1%
final_flowers mean       62.67       52.27
final_flowers median     40.0        30.0
throughput           10.97 r/s    9.70 r/s   (91.2ms/run -> 103.1ms/run, +13.1%)
```

Every metric the task asked to check moved the right way: act-10 failures
dropped (the number that was supposed to move, per the task, did), the
`final_act_best_p` distribution shifted up rather than just the pass/fail
line (median +0.073, fewer runs entering the final act already hopeless),
and `final_flowers` went *down*, not up — the stricter prioritization is
spending more of the budget it has, not hoarding because nothing clears a
new bar. Cost (+13.1%) is inside the ~20% budget the task set, so no cheaper
approximation was needed. This is a single matched-seed before/after, not a
formal paired McNemar test (`_paired_clear_summary`'s `diverged()` needs a
decision-level fingerprint this comparison doesn't have one of yet, since
both arms share the same policy classes and only differ by constant) — the
consistent direction across five independent metrics (failures, clear rate,
both best_p summary stats, flowers) is the evidence, not a single p-value.

**What this does not fix, confirmed by direct re-trace:** the exact run
that motivated this task (`base_seed=1234`, run_index=0) still fails
act 10 after this change, unchanged. Its late-game recruit offers had a
provably zero marginal contribution to the final-act matchup (verified
above, unpruned search included) — the roster's strong members were already
vigor-exhausted on comfortably-won earlier acts, and no purchase decision
available at that point could put them back. Recruiting only controls
*whether* a body is in the active roster; *which* four of them a myopic,
no-lookahead `TeamPolicy` spends on which act is Roadmap item 7 (lookahead
team/recruit policy), explicitly out of scope for this task per its own
scope warning. Some fraction of the remaining act-10 failures are downstream
of that gap and won't close until item 7 lands.

**Finished by:** updating `CLAUDE.md` Invariant 5 with the resulting rule
(the shared `projected_final_act_p` metric, both call sites, the measured
before/after, and the explicit "does not fix every loss" caveat).
`python test_anchors.py` passes: whale 100.0%, realistic 79.0%, scuffed
0.0%, scouting anchor n_diverged=287/300 z=-0.54 (not a fail).

---

### 2026-08-10 — Two variance investigations: act-10 concentration confirmed, free_recruit roster-size story does not hold up

Task: measure (not change) where the model's variance actually comes from,
on two fronts flagged as risks to the comparative-analytics roadmap items
(10, leave-one-out; 11, build sensitivity). Both were measured against the
current (post-`projected_final_act_p`-fix) code with the project's default
policy stack (`GreedyTeamPolicy`, `RoleGapRecruitPolicy`,
`BestOddsOpponentPolicy`, `LookaheadEconomyPolicy`, `VigorAwareArcanaPolicy`
— same as `test_anchors.py`'s realistic anchor), `base_seed=1234`, N=2000,
full-trace (`n_traces=n_runs`) so every act's `p_win` and every shop-phase
`EconomyEvent` was captured, not just the default 3-run sample.
`simulate._fill_selection_diagnostics` was monkeypatched to a cheap stand-in
for the run (in-process only, not committed anywhere) — the real one calls
`team_policy.rank()` a second time purely for runner-up diagnostics this
measurement didn't need, and skipping it made tracing all 2000 runs cost
about the same as the normal untraced batch (296-484s, 4-7 runs/sec,
comparable to the parallel throughput CLAUDE.md's open questions already
cite). Script kept in the session scratchpad, not the repo, per the task's
"propose, don't change" scope — no source file was modified.

**1. Act 10 concentration, quantified.** Confirms the task's framing, more
starkly than the illustrative batch it quoted:

```
act  name                        fails  %fails  n_faced   p10   p50  mean   p90  boss  top5_share
  1  Ruin machina incursion           0   0.0%    2000   1.00  1.00  1.00  1.00   .
  2  Tainted phantasm swarm           0   0.0%    2000   1.00  1.00  1.00  1.00   .
  3  Knuckle Duckle                  22   5.6%    2000   0.99  1.00  0.97  1.00   Y   21.8% (top5, 221 distinct teams)
  4  Ley line defense                11   2.8%    1978   0.94  0.99  0.97  1.00   .
  5  Bounty hunt: mimics & nobushi     3   0.8%    1967   1.00  1.00  1.00  1.00   .
  6  Hiljetta                         0   0.0%    1964   0.99  1.00  1.00  1.00   Y   14.5% (top5, 404 distinct teams)
  7  Overseer network assault         0   0.0%    1964   0.99  1.00  1.00  1.00   .
  8  Overseer network core            0   0.0%    1964   0.98  1.00  0.99  1.00   Y    5.9% (top5, 710 distinct teams)
  9  Abyss mage bounty hunt           4   1.0%    1964   0.99  1.00  0.99  1.00   .
 10  Perpetual Mechanical Array     351  89.8%    1960   0.15  0.72  0.63  0.99   Y   10.9% (top5, 559 distinct teams)
```

391 total failures, 89.8% of them at act 10 (even higher than the 87% the
task's illustrative batch quoted — that batch predated the
`projected_final_act_p` fix from the previous session-log entry, whose own
"after" numbers this run reproduces almost exactly: 351 act-10 failures, 391
total, 80.5% clear rate, matching the earlier entry's 351/391/80.5% to the
run). Every act except 3, 4, and 10 sits at `p50 >= 0.99` — acts 1-9 (minus
3/4's mild wobble) are a near-certainty runway; act 10 is the only one with
real spread (`p10=0.15`, `mean=0.63`), confirming it's the genuine wall.
Boss-team concentration corroborates this from a different angle: act 3
(`wants_lunar_charged`, a real structural answer) has the tightest top-5
(21.8%, 221 distinct winning teams across 1978 clears), act 8 (no hard gate)
the loosest (5.9%, 710 distinct teams) — exactly the "does composition
matter to this boss at all" signal CLAUDE.md's Invariant 6 boss-table logic
already uses. Act 10's own concentration (10.9%, 559 distinct teams) sits
between the two, and lower than act 3's despite deciding 90% of failures —
consistent with the "runway" framing: act 10 isn't won by one correct
composition, it's won by whichever team is still standing, which is a
function of the whole run's resource path, not a single strategic insight.

**2. `free_recruit` and roster size: the specific mechanism proposed does
not hold up; a weaker, more diffuse effect does.** Per-run free_recruit
count, active roster size (start_roster + free_recruit + purchased_recruit,
derived from summing recruit-shaped `EconomyEvent`s across the trace, not a
new field on `RunResult`), and act-10 outcome, restricted to the 1960/2000
runs that reached act 10 (same `final_act_pop` restriction
`analytics.summarize` already uses for its own final-act correlations):

```
free_recruit_count: mean=1.49  median=1  distribution 0:537 1:617 2:435 3:250 4:101 5:42 6:8 7:6 8:4
roster_size:         mean=22.84  median=23  min=9  max=29  stdev=2.01

corr(free_recruit_count, act10_won)              = +0.160
corr(roster_size,        act10_won)              = -0.034
corr(free_recruit_count, roster_size)             = +0.413
corr(purchased_recruit_count, roster_size)        = +0.760

corr(free_recruit_count, final_act_best_p)        = +0.229   (continuous, less noisy than the binary win)
corr(purchased_recruit_count, final_act_best_p)   = -0.347
corr(roster_size, final_act_best_p)               = -0.112
corr(total_shop_picks, final_act_best_p)          = +0.344
corr(total_shop_picks, free_recruit_count)        = +0.480

act10_clear_rate by free_recruit_count: 0->73.6%  1->80.8%  2->85.9%  3+->90.5%
act10_clear_rate by roster_size quartile: Q1(19-22)->82.4%  Q2->82.2%  Q3->82.2%  Q4(24-29)->81.4%
final_act_best_p  by roster_size quartile: Q1->0.687  Q2->0.637  Q3->0.610  Q4->0.599
```

The task's hypothesis was specifically that free-recruit-driven **roster
size** is the mediator ("more roster, more survives to act 10"). The data
contradicts that specific mechanism: `roster_size` vs. act-10 outcome is
essentially flat-to-slightly-negative (quartile clear rates 82.4/82.2/82.2/
81.4%, `final_act_best_p` actually *declining* from 0.687 at the smallest
rosters to 0.599 at the largest), not the rising staircase the mediator
story predicts. `purchased_recruit_count` — the dominant driver of roster
size (r=+0.76, nearly double `free_recruit_count`'s r=+0.41) — correlates
*negatively* with `final_act_best_p` (-0.35). The most likely read: this is
reverse causation from `LookaheadEconomyPolicy` itself, which recruits more
aggressively precisely when the currently-projected team is weak (that's
its whole design, per Invariant 5/`projected_final_act_p`) — a run that
bought a lot of bodies is very often a run that *needed* to, not one that
came out ahead for having them. `free_recruit_count`, by contrast, is
mostly exogenous RNG (the panel-kind draw and the mystery-outcome roll are
both outside policy control, unlike which slot the policy chooses to buy),
which is likely why it's the one that shows a real, if modest, positive
link to `final_act_best_p` (+0.23) — but `total_shop_picks` (how many
panel-rounds a run's economy chained that break, mostly a function of how
much flower/vigor headroom it had) correlates about as strongly with both
`final_act_best_p` (+0.34) and `free_recruit_count` (+0.48), so
free_recruit's own effect is at least partly proxying general economic
headroom/luck rather than a specific "extra body" effect — consistent with
`corr(free_recruit_count, final_flowers)` coming back essentially flat
(+0.07), which rules out "free recruits bank flowers for something else"
as the mechanism too. None of this is a paired-CRN causal measurement
(Invariant 1's own standard for A/B claims) — it's observational
correlation across one batch, and confounded exactly as described above;
a real causal answer would need a matched-seed A/B that forces
`free_recruit` on/off (or reweights it) at the same run indices, which
wasn't in scope here.

**What this means for the task's follow-up question:** the specific
"promote the Mystery Cache rebuild to highest-leverage" conclusion the task
flagged as a possible outcome is **not** supported by this data — the
mechanism proposed (free_recruit -> bigger roster -> better act 10) doesn't
show up, and roster size is close to a non-factor once a run reaches act
10. There may still be a real, smaller free_recruit/economy-luck effect
(+0.23 on `final_act_best_p` is not nothing), but it looks like it runs
through something other than headcount — plausibly general shop-phase
headroom rather than the free-recruit mechanic specifically. This softens,
rather than sharpens, the case for prioritizing the deferred Mystery
Cache/Wondrous Boon rebuild on this evidence alone.

**Finished by:** this entry. `CLAUDE.md` was intentionally left unchanged —
these are findings pending the user's answers to the two questions raised
(is act 10 correctly the season's only real wall, or are acts 1-9 under-
calibrated; and does the roster-size story change anything about the
Mystery Cache rebuild's priority), per the task's explicit "propose, don't
change" scope. No source file was modified; the measurement script lives
in the session scratchpad only.

**User's answer, and a follow-up research pass (same day):** on the act 1-9
calibration question, the user reported that clearing with `roster.json`'s
actual cast (2 arcana, 7 stella) felt manageable but required real care —
specifically rationing which characters got fielded on intermediate acts so
strong ones would still have vigor for bosses. That's consistent with this
sim's own numbers (acts 1-9 fights themselves resolve at `p50 >= 0.99`) —
the difficulty the user described is a resource-allocation problem, not a
per-fight coin-flip, which is exactly what vigor scarcity is supposed to
model. The user explicitly does **not** want `enemy_level`/`total_hp`
touched on this evidence, and instead pointed at the shop-phase card-weight
model as the more likely source of under-modeled mid-game difficulty, based
on real play:

1. Mystery Cache draw rate may decay within a run after each one taken —
   the user's mental model is a first-draw base rate multiplied by some
   factor <1 per repeat pick, softly ceiling-ing out around 8-10 per run.
   They cited the "Fate's Unpredictable Favor" achievement (8+ Mystery
   Caches in one clear) as their reference point for what's actually
   achievable.
2. Companion Event (recruit) draw weight may fall as current cast size
   grows, with Boon-event weight rising to compensate — the user reports
   rarely fielding more than 12-15 characters in real play, well under
   both `roster.json`'s 29 and this sim's own measured ~22-23-character
   average end-of-run active roster (Investigation 2's N=2000 batch,
   above).
3. Asked to verify: is there a real recruit event that adds a character
   from outside the pre-set Alternate Cast (i.e. does `free_recruit`'s
   "recruit from the whole `unrecruited` bench" framing overstate what a
   real Mystery Cache can grant)?

Checked (3) via live web research (`game8.co`'s Imaginarium Theater guide,
version 6.7): **confirmed** — real Companion Events only ever offer
characters from the Alternate Cast set at the challenge's start; there is
no event that recruits from outside that pre-set pool. This does *not*
mean the sim's `recruit_broad`/`recruit_elemental` slots are wrong the way
the user worried, though: `unrecruited` (this sim's draw pool for both
slot kinds) is itself already the pre-set-at-run-start bench (`roster.json`
minus the 6 openers) — the same concept as the real Alternate Cast, just
under a different name. The real gap this research surfaces is narrower
and already-documented: `free_recruit` (the Mystery Cache outcome, not the
Companion Event slot kind) still has no confirmed real analogue, per
`models.py`'s existing docstring on it.

(1) and (2) could not be confirmed or refuted — searched multiple guide
sites (`game8.co`, the Fandom wiki's Events page returned HTTP 402 and
couldn't be fetched, `hutaobot.moe`) and none document internal
draw-probability mechanics at this level of detail; this is datamined-
probability territory public guides don't cover. Not applying either
hypothesis to `EconomyConfig` — both are unverified and, per the user's own
framing, would need calibration work even if confirmed. Recorded as new
specific sub-items under CLAUDE.md's Known Open Questions (the Mystery
Cache/Wondrous Boon rebuild bullet) for whoever picks that up next, per the
user's steer that this is the more promising lever than enemy HP if acts
1-9 ever do need more real difficulty. On Investigation 2's Mystery Cache
rebuild prioritization question, the user did not take a position ("not
sure / need to think") — left as-is, un-reprioritized.

---

## Backfilled from the pre-split CLAUDE.md

### Invariant 1 (CRN / RNG discipline) — shop phase RNG model

The shop phase's current pick-one/reroll/redraw loop (each round draws a
fresh panel, the policy picks or rerolls, and picking anything — including a
free Mystery Cache — redraws for another round) replaced an older
fixed-slot-count shop model. (Round 3, P9.)

### Architecture — `analytics.summarize` act-10 correlation (Round 4, R4)

The act-10-outcome correlation used to key off raw fieldable *count*, which
didn't discriminate well: a run can scrape through on 6 fieldable characters
or fail on 9 — WHO is left fieldable is what matters, not how many. Switched
to `RunResult.final_act_best_p` instead.

Separately, the same-batch "clear rate | arcana attempted vs skipped" split
that used to live in the same report was removed entirely: it was
confounded, since which runs attempt arcana is itself a function of roster
strength, so the attempting runs were already the stronger runs and the
comparison never meant what it looked like it meant. Replaced with
`simulate.compare_arcana_policies`, a paired-CRN A/B between
`VigorAwareArcanaPolicy` and a new `NeverArcanaPolicy` baseline, same seeds
both arms — see the CLAUDE.md Invariant 6 lesson about pairing by run index,
same idea applied here.

### Invariant 4 — `ThresholdTeamPolicy` cost-minimization (Round 3, P0)

Before this fix, a pure `p >= bar` cut let a team sitting right at the bar
get selected on noise, and without cost-minimization at all the policy was
drifting back toward maximizing `p` and burning strong units (openers
included) on trivially easy acts — defeating the entire point of having a
threshold policy in the first place. Fixed by making `ThresholdTeamPolicy`
field the cheapest team among those clearing `bar + SAFETY_MARGIN`, rather
than the highest-`p` one.

### Invariant 4 — `ThresholdTeamPolicy` gate-scarcity cost (Round 4, R1)

Before the scarcity-cost addition to `_team_cost`, "cheapest" was just raw
`char_offense`+`char_sustain`. That made a freshly-recruited high-investment
unit look "expensive" and the irreplaceable Lunar-Charged pair (Flins/Aino)
look "cheap," so cost-minimization was actively spending the one combination
the roster couldn't replace, on acts 1-2, before Knuckle Duckle (act 3) ever
needed it. Fixed by adding `GATE_SCARCITY_BOTTLENECK_COST`/
`GATE_SCARCITY_BACKUP_COST`, an opportunity-cost premium for spending a
character who's one of the few fieldable answers to an upcoming hard
reaction gate, threaded through via the new optional `remaining_acts`
parameter on `TeamPolicy.select`/`OpponentPolicy.choose`.

Before/after smoke-test evidence (small samples, not a full batch, but the
direction was unambiguous): pre-fix, act 1 fielded `Flins, Yelan, Aino,
Ororon` and act 2 fielded `Flins, Aino, Ororon, Beidou` — both Lunar-Charged
pieces spent before act 3 every time. Post-fix, act 1 fielded `Skirk, Yelan,
Aino, Ororon` (Flins held back) and act 2 fielded `Skirk, Chevreuse, Yelan,
Ororon` (both held back), with Flins+Aino then actually fielded together at
act 3 (Knuckle Duckle) at `p=1.00`. A 100-clear boss-team aggregate
afterward showed `Flins, ..., Aino` combinations as 4 of the top 5 most
common Knuckle Duckle winning teams (10%, 6%, 6%, 6%). If this regresses
(Flins/Aino disappearing from act-3 boss-team stats again), check
`_gate_scarcity_cost` and `_upcoming_hard_gate_tags` first.

### Invariant 5 — the vigor-bankruptcy incident (pre-round, undated)

This bit the project once already: every anchor failed from vigor
bankruptcy, not weak scoring, when `event_slots_per_break`/
`event_type_weights` were first calibrated too low and
`LookaheadEconomyPolicy`'s vigor-awareness was too weak a nudge to reliably
outrank other purchases. Fixed by raising the event supply and by giving an
outright vigor deficit a large, dominant value (`VIGOR_CRISIS_VALUE`) rather
than a small tiebreaker bonus. This is why the whale anchor is the fastest
tell for a vigor-supply regression today.

### Invariant 6 — scouting-anchor noise investigation (Round 4, R5 + follow-up)

The scouting-anchor comparison (`best_odds >= random_opp`) is inherently
noisier than the other three anchors, because `BestOddsOpponentPolicy` and
`RandomOpponentPolicy` diverge in downstream RNG consumption the moment they
pick different opponents (Invariant 1) — a close single-seed result (within
a point or two) used to be treated as expected noise.

First pass (R5) averaged both arms across 3 independent seeds instead of
trusting one — an improvement, but it *still* failed consistently (~2-3pt
gap, same direction, at both N=300 and N=75), which read as a real
regression rather than noise. Investigated further with a proper **paired**
comparison (`simulate.compare_opponent_policies` — same run indices both
arms, same shape as `compare_arcana_policies`) at N=400: `z=-0.18`, "only X
cleared" counts nearly balanced (15 vs 16) — conclusively noise after all.

The bug was in the *anchor's own methodology*, not the model: running each
arm as an independent, unpaired batch (even averaged over several seeds)
doesn't use CRN's pairing at all, so it has far less statistical power per
run than a paired comparison — it never cancels out the shared,
run-index-specific variance (how favorable a given seed's shop/recruit RNG
happened to be), which is exactly what pairing is for. `test_anchors.py`
now calls `compare_opponent_policies` directly (a single paired batch at
`N`, no multi-seed averaging needed — pairing already has more power per
run than the old unpaired 3-seed version did). The general lesson from this
(always pair by run index rather than comparing independent batches' means)
is recorded as a live rule in `CLAUDE.md` Invariant 6.

### Invariant 6 — whale/scuffed anchors sit at the rails (Round 4, R5)

The whale/scuffed clear-rate anchors sit at 100%/0%, which can't detect a
regression that moves the model the wrong direction without crossing the
98%/2% pass/fail bound. Fixed by having `test_anchors.py`'s `run_summary`
(used by `main()`) print `avg_acts_cleared` alongside each scenario's clear
rate, as a graded, non-saturating signal to watch even when the pass/fail
line doesn't move.

### Invariant 6 — realistic anchor vs `main.py` gap (Round 4, R5)

A 37-point gap (43.3% anchor vs. 80.0% `main.py`) was reported once for the
"realistic" roster scenario. Direct comparison at matched code state found
no misconfiguration — 76.3% (N=300, anchor config) vs. 80.5% (N=600,
`main.py` config), well within sampling noise for that N. The earlier 43.3%
figure was almost certainly captured at a different point in this project's
fix history (the realistic rate moved by ~24 points from the R8 boon-mechanic
fix alone, see the economy section below) and re-quoted after the code had
moved on — the reminder that any specific percentage cited in past notes
(including `CLAUDE.md` itself) is a snapshot, not a live value, comes from
this incident.

### Invariant 8 — Lunar-Charged roster tagging history (Round 3–4)

The set of characters tagged as Lunar-Charged converters/enablers in
`data/roster.json` has changed shape more than once: Ineffa was added as a
converter in Round 3; Clorinde (converter) and Columbina (second enabler)
were added in Round 4 (R7). Columbina became recruitable as of Round 4 — an
earlier version of this doc said she wasn't recruitable yet; that note is
now stale and was removed. This is exactly why `CLAUDE.md` tells sessions to
check `data/roster.json` directly rather than trust a specific character
list written in prose.

The lone-converter activation rule also changed shape (Round 3 addendum,
confirmed by the user): what used to be a *bonus* layered on top of an
already-active lone-converter tier (old condition:
`len(lunar_charge_members) >= 2 or (lunar_charge_members and
enabler_members)`) became the *activation condition itself* — a lone
converter with no backup no longer triggers Lunar-Charged at all, it just
falls back to the ordinary generic-synergy tier.

### Economy / shop phase — real event catalog discovery (Round 4, R3)

The user supplied the real Mystery Cache / Wondrous Boon event list from the
wiki. It showed the sim's default outcome tables included two things that
don't exist in the real game: a standalone "lose all your Flowers" outcome,
and a standalone recruit-lockout outcome. The one lockout-shaped real event
("Consecutive Countermeasures") turned out to be a compound card — a free
boon that *also* locks out recruiting — not a pure negative outcome. Both
were removed from `models._default_mystery_outcomes`/
`_default_rare_mystery_outcomes`. This same research pass also surfaced how
much richer the real catalog is than the sim's model overall (cost
discounts, Alternate Cast cycling, compound bundled effects, a pity
mechanic) — carried forward as a live open question in `CLAUDE.md`, not
resolved yet.

### Roadmap item 5 — `representative_run` (Round 3, P3)

Added alongside `best_run` because `best_run`'s ranking (`_run_rank_key`)
explicitly prefers more arcanas cleared/stellas/progress, which
systematically surfaces a run that got there on favorable rolls — the least
informative trace to eyeball for "do team choices look sane." Round 3's
report of "3 of 4 displayed traces clearing both Arcana Challenges despite a
summary line claiming only 6% of runs do" initially looked like it might be
a counting bug in `arcanas_cleared`/`both_arcanas_rate` — see "Confirmed
non-issues" below; it wasn't, and `representative_run` (median run by
`acts_cleared` among clean, no-restart runs) was the actual fix for the
"which trace should I eyeball" problem.

### Roadmap item 10 — leave-one-out cost arithmetic (Round 4, R6)

Before starting leave-one-out analytics, someone did the arithmetic: at the
per-run cost at the time, a 30-arm leave-one-out at 1000 runs/arm was
roughly 10 hours. That's the origin of the guidance (still live in
`CLAUDE.md`) to run the 30 arms with a cheap, deterministic economy policy
first and validate against the expensive policy on a small subset, rather
than reaching straight for `_quick_score`-style approximation.

### Known open questions — boon dead-card measurement (Round 3, superseded)

A Round-4-era 1500-run batch found the hydro-electro (Electro-Charged/
Lunar-Charged) boon reading as a near-dead card around 35% of the time —
whenever the evaluated team happened to include a Lunar-Charged converter,
`apply_blessing_state`'s exemption made the boon's own Δp exactly `0.000` in
the valuation. Purchase counts at the time: Freeze bought 142 times /
Superconduct 172 / this boon only 96, across the same batch.

**Marked stale as of Round 3** — two things changed after this was measured
that likely shrank the effect: (a) the Lunar-Charged gate (Invariant 8) now
requires a converter to be backed up by an enabler or a second converter,
not just present alone, so "team includes a converter" and "team is
actually triggering Lunar-Charged" stopped being the same population — the
exemption only fires for the latter now; (b) the shop phase itself was
rewritten from a fixed-slot knapsack to the pick-one/refresh loop (P9),
which changed purchase volume and mix per break entirely. The underlying
mechanism (the policy reusing one pre-purchase team for valuation) is
unchanged and still worth watching for — that live uncertainty is carried
forward in `CLAUDE.md` — but the specific 35%/142/172/96 numbers above are a
frozen snapshot, not a current measurement. Re-measure with a fresh batch
before quoting a number.

### Known open questions — `LookaheadEconomyPolicy` performance regression (Round 3, P6)

Performance regressed sharply (~2.5s/run measured by profiling) after the
P9 panel-refresh redesign, on top of the general slowdown the economy layer
already introduced. Cause: "how many times a break calls
`EconomyPolicy.plan()`" went from a small fixed count (one call per fixed
slot) to a variable, often-larger one — a break can now span many panel
rounds (empirically ~4-5 on average, profiled on the real roster) — and
`plan()` was recomputing its "no purchase" baseline team search from scratch
on every single call.

Fixed by memoizing `LookaheadEconomyPolicy`'s baseline team search
(`_base_teams_and_p`) and `recruit_value`/`boon_value` themselves, each keyed
by exactly what they actually read (fieldable roster by name, blessing/
reaction state, which lookahead opponents are in play, `len(remaining_acts)`,
and — for `recruit_value` only — total roster vigor) on the policy instance.
This is exact memoization of a pure computation (no RNG touched, so CRN is
unaffected), not an approximation — recovered roughly 2.5x (~1000ms/run,
down from ~2.5s/run). Profiling showed the cache hit rate is limited by
design, not a tuning miss: recruiting is both the most common winning pick
AND the thing that invalidates every one of these caches, so the rounds
that most need the speedup are also the ones the cache can't help most. The
memoized version is what's live in the code today; the pre-filtering idea
(`_quick_score`-style approximation) discussed as the next lever is still
just an idea, not implemented.

---

## From `docs/unfiled-notes.md` (folded in 2026-08-09)

The following was recorded by an earlier session directly into
`docs/unfiled-notes.md` rather than `CLAUDE.md`, and is preserved here
verbatim (lightly re-headed) as part of the 2026-08-09 history split.

### Dead ends (don't retry these)

- First hypothesis for the scouting-anchor "failure" (Round 4) was that R1's
  new scarcity term in `_team_cost` was the cause: `GreedyTeamPolicy.select`'s
  EPS-band tie-break could in principle pick a team up to `EPS` below the
  true best `p` for scarcity reasons, and `BestOddsOpponentPolicy` scouts by
  calling `select()` per candidate opponent — so a scarcity-biased pick
  could in theory skew which opponent looks best. Abandoned once a pre-R1
  single-seed run (R8+R3 only, no scarcity term at all) turned up showing the
  *same* ~2pt gap — the real cause (the anchor's own unpaired methodology,
  see the Invariant 6 entry above) predates R1 entirely. Worth remembering
  if scarcity-cost tuning ever comes up again: it plausibly *could* bias
  scouting in principle, but it demonstrably isn't why this specific anchor
  read as broken.
- Tried making the boon buy-floor fully permissive (`value > 0`, no minimum)
  to fix boon underbuying. Pushed boon-buy-rate to 35% and cut leftover
  flowers to 134, but broke the scouting anchor across multiple seeds --
  burns the finite unrecruited bench on near-worthless recruit picks that
  matter more later. `MIN_BUY_VALUE = 0.005` is the calibrated middle
  ground; don't re-attempt a fully-permissive floor.
  **Caveat (Round 4):** the scouting anchor this entry cites as evidence
  used the old, since-fixed independent-samples methodology (see the
  Invariant 6 entry above) -- which has a real, confirmed tendency to read
  as "failing" from pure noise, even across several seeds. Whether the
  permissive floor actually hurt scouting, or just tripped the same
  false-positive the Invariant-6 investigation found, was never re-checked.
  Not asserting the original conclusion is wrong — just that it should be
  re-verified with `simulate.compare_opponent_policies` (paired + z-score)
  before being trusted as strongly as the original wording implies.

### Confirmed non-issues (checked, ruled out)

- Late-act (8-10) failures do **not** correlate with vigor scarcity: only
  0.6% (2/361) of late failures had <4 spare vigor in a 1500-run batch, and
  mean final spare vigor across all runs is ~9. If late-game clear rate ever
  looks low, the cause is fight difficulty, not recruit/vigor supply --
  don't reach for "recruit more aggressively" as the fix without checking
  this first.
- Boon-slot supply sampling is correct: measured slot-kind frequencies
  across ~1770 sampled shop phases matched `event_type_weights` almost
  exactly (e.g. boon: 1.19 actual vs 1.25 expected per phase). If boon
  purchase rates look off again, the cause is valuation (see the
  Lunar-Charged dead-card note in `CLAUDE.md`'s "Known open questions"), not
  the draw mechanism.
- The `arcanas_cleared`/`both_arcanas_rate` counters are not buggy (Round 4,
  P4). Round 3's report showed 3 of 4 displayed traces clearing both Arcana
  Challenges despite a summary line claiming only 6% of runs do -- looked
  like a counting bug (reset on failure, counting attempts not clears,
  etc.), and none of those candidates panned out on inspection. Direct
  verification (500-run batch, manual recount from raw `RunResult` objects
  bypassing `summarize()` entirely) matched the aggregate exactly. The
  appearance of a bug was two unrelated things stacking: `best_run`'s
  ranking (`_run_rank_key`) explicitly sorts on `arcanas_cleared` before
  `stellas`, so the "best run" slot is *supposed* to over-select for arcana
  clears -- that's 1 of the 3 anomalous traces, by design, not a bug (this
  is exactly what Round 4's `representative_run` addition was for). The
  other 2 were an unlucky draw among the first-3 trace sample under the
  *old*, much more permissive arcana policy (pre-P1-recalibration), which
  attempted (and thus could clear) arcana far more often than the
  recalibrated policy does now. If arcana stats ever look inconsistent again,
  re-verify with a direct recount before assuming the counter itself is
  wrong -- it wasn't, twice now.

### Measurements worth remembering

- Arcana attempt-rate recalibration numbers (Round 4, P1): the first
  vigor-reservation fix (separating the mandatory-act margin from the
  other-pending-challenge reserve) over-corrected to 0 attempts in a 300-run
  batch -- traced to `other_pending_reserve` assuming a full
  `arcana_max_restarts`-deep worst case for *every* other pending challenge
  simultaneously, which demanded ~44 vigor just to consider a first attempt
  with 2 challenges pending (essentially unreachable). Dropping that
  multiplier (reserve one attempt each, not a full worst-case each) brought
  it to a plausible ~10-14% attempt rate (150-run batches, both
  `GreedyTeamPolicy` and `ThresholdTeamPolicy`). If arcana attempt rate ever
  reads as suspiciously 0% or fixed constants get re-tuned in this area,
  check whether `other_pending_reserve` picked up a multiplier again --
  that's the specific lever that zeroed it out last time.
- Offense overkill vs the p≈0.99 comfort threshold, quantified per act
  (1500-run batch, dps-objective acts only): 3.81x at Act 1, 2.62x at Act 2,
  tapering to ~1.2-1.4x through the mid-game, and 0.71x (i.e. *under* the
  comfort threshold) at Act 10. Concrete evidence Act 10 is the genuinely
  tight fight and early acts waste vigor on unnecessary overkill -- the
  strongest case yet for prioritizing Roadmap item 7 (lookahead team
  policy).
- Why Skirk (highest crit_value/build_rv in the roster) goes unfielded for
  entire runs despite being an Opening Character: not a scoring bug
  (`crit_value` and `needs_healer` both confirmed reading correctly).
  Three individually-correct mechanisms compound: (a) her win probability
  saturates at the same p≈1.0 ceiling as cheaper alternatives at acts like
  Hiljetta, so fielding her wins nothing there; (b) `GreedyTeamPolicy`'s
  cost-tiebreak (`_team_cost`, summing *raw* uncrushed offense) actively
  prefers cheaper teams once at that ceiling, and her high raw power makes
  her the expensive option worth saving, not spending; (c) pairing her with
  Arlecchino triggers the multi-DPS penalty against her specifically since
  Arlecchino's raw offense is higher. Same root cause as the overkill
  finding above -- myopic, no-lookahead selection, not a per-character bug.

### Character kit research: confirmed no special modeling needed

Researched and ruled out for a `buff_elements`/kit-specific tag (don't
re-research unless their real kit changes): **Ororon** (off-field Electro
sub-carry with a self-conditional buff, not team-locked), **Furina**
(Salon Solitaire/Fanfare buffs scale off HP/Arkhe, not element-locked),
**Layla** (Dawn Star buff is universal HP%-scaled, not element-locked).

### Flagged to the user, not applied

- **Dahlia role mismatch**: her real kit is a Max-HP-scaling Hydro Shielder
  (shield + attack-speed buff), confirmed via research -- but
  `data/roster.json` has her as `role: "support"`, which uses
  `ROLE_SUSTAIN_WEIGHT=0.5` instead of a shielder's `2.0`, undercrediting
  her sustain. Not changed unilaterally since it's a role reclassification
  with real scoring consequences and wasn't explicitly requested. Still
  unapplied as of the 2026-08-09 history split — check `data/roster.json`
  before assuming this was ever fixed.

### Scope decisions worth revisiting later

- The real game has a separate "Moonsign" tier system (Nascent Gleam at 1
  Nod-Krai character on the team, Ascendant Gleam at 2) that scales buff
  *magnitude* for Nod-Krai characters -- distinct from whether Lunar-Charged
  triggers at all (that only needs one converter). Originally deferred as
  not worth modeling separately, on the premise that the roster maxed out at
  exactly 2 Nod-Krai characters (Aino + Flins) -- the constant
  `LUNAR_CHARGE_FULL_STACK_BONUS` (renamed from an older name in Round 3,
  P8a, when the gate itself was reworked to require a backed-up converter
  rather than a lone one) already captured the practical "2 present" case
  for that roster shape.
  **That premise no longer holds, as of Round 4:** the roster no longer maxes
  out at 2 -- Ineffa (Round 3) and Clorinde (Round 4) were added/retagged as
  converters, and Columbina (Round 4) as a second enabler, so a real 3-piece
  stack ("Aino + Flins + Ineffa"-shaped, or similar) is now buildable. Worth
  actually revisiting this Moonsign-tier scope decision now that the
  precondition for deferring it no longer holds, not just fixing the names.
  Not yet revisited as of the 2026-08-09 history split.

### Gotcha for reading old traces/logs

- Before a fix to `economy.py` (Round 4 era), rerolled shop-panel slots never
  generated their own `reroll` trace event -- only the final buy/skip
  outcome (after rerolling already happened) was logged. If you're looking
  at trace output saved before this fix, reroll usage will appear to be
  zero even when it wasn't; that's a logging artifact, not evidence rerolls
  weren't firing.

---

## Unresolved conflict

None found. The content of `docs/unfiled-notes.md` was consistent with, and
in most cases directly supported or explained, what was already in
`CLAUDE.md` (e.g. the scouting-anchor dead-end explicitly cross-references
the Invariant 6 fix; the Dahlia and Moonsign items were already flagged as
open/unapplied in the source file, not contradicted). No note asserted
something CLAUDE.md's rules currently contradict.
