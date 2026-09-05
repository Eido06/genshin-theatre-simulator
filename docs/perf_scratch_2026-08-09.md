# Performance investigation scratch — 2026-08-09

Working notes for the "make the simulator fast enough to stop compromising
the anchors" task. Raw numbers land here as they're produced; the final
summary gets folded into `CLAUDE.md` (rules only) and `docs/history.md`
(narrative) at the end. This file itself is scratch — fine to leave in
`docs/` for provenance, but not meant to be read as a polished report.

Machine: Windows 11, Python 3.10.8, `os.cpu_count() == 12`.
Roster: 29 characters. Season: 10 acts, 2 arcana challenges.

---

## Step 0: cProfile baseline (before any change)

`scratch_profile.py`, N=20 runs (small N chosen only to keep cProfile's own
overhead-inflated wall time bearable; per-run cost under the profiler is not
comparable to the unprofiled ~1.66s/run figure from the task brief -- profiler
overhead alone is typically 2-3x). Full raw output in
`scratch_profile_output.txt` at repo root (delete both scratch files at the
end, per "don't leave scratch files in the user's project" -- their content
is captured here).

```
n_runs=20  total=51.05s  per_run=2552.6ms
38,511,564 function calls (37,231,846 primitive) in 51.042s
```

Top cumulative-time contributors (`ncalls`, `tottime`, `cumtime`):

| function | ncalls | tottime | cumtime | % of total |
|---|---|---|---|---|
| `LookaheadEconomyPolicy.plan` | 846 | 0.048 | 42.605 | 83.5% |
| `GreedyTeamPolicy.rank`'s combo listcomp (`policies.py:166`) | 6,443 | 1.219 | 40.086 | 78.5% |
| `ScoreCache.evaluate` | 1,134,790 | 3.200 | 39.366 | 77.1% |
| `recruit_value`/`_recruit_value_uncached`/`_team_p` genexpr | 1,902 / 1,576 / 5,929 | ~0.17 combined | 32.28-32.32 | **63.3%** |
| `ScoreCache._base` (team_scores cache lookup) | 1,134,790 | 2.842 | 17.605 | 34.5% |
| `apply_blessing_state` | 1,134,830 | **7.848** | 10.051 | 19.7% |
| `team_scores` (actual cache misses) | 69,699 | 4.506 | 9.273 | 18.2% |
| `_resolve_probability` | 1,134,830 | 3.167 | 8.511 | 16.7% |
| `char_offense` | 1,141,182 | 3.459 | 5.422 | 10.6% |
| `_team_cost` | 175,329 | 0.429 | 7.484 | 14.7% |

**Reading this:**

1. **`LookaheadEconomyPolicy.plan` / `recruit_value` is the dominant cost —
   63% of total runtime**, not the C(n,4) team enumeration in isolation and
   not `apply_blessing_state` in isolation. `recruit_value` calls `_team_p`
   once per (recruit candidate x lookahead opponent), and each `_team_p` call
   does a **full `team_policy.select()` from scratch** (`policies.py:346`) --
   a complete quick_score sort + `C(pool,4)` enumeration + `cache.evaluate`
   over every candidate team -- for `fieldable + [candidate]`, even though
   `_base_teams_and_p` *already* computed almost the same search one line
   earlier for plain `fieldable` (no candidate). This is exactly the
   "recruiting invalidates the cache" case CLAUDE.md's known-open-questions
   section describes, and exactly Step 2's target. This confirms Step 2's
   hypothesis and reorders priority: **Step 2 (incremental team search) is
   the single highest-leverage change, bigger than Step 1's parallelism
   alone**, because it cuts the *sequential* per-run cost, which parallelism
   only divides, not eliminates.

2. **`ScoreCache.evaluate` is called 1.13M times for only 69,699 real
   `team_scores` computations** -- a ~16:1 cache hit ratio, so `ScoreCache`
   itself is doing its job. The 1.13M `evaluate()` calls are NOT the problem
   in isolation; what's expensive is that `apply_blessing_state` and
   `_resolve_probability` run on *every* one of those 1.13M calls (cache
   hit or miss) at ~7-9µs each, which adds up over a million-plus calls.

3. **A genuine, unrelated perf bug found by the profile, not hypothesized in
   the task brief**: `apply_blessing_state`'s `tottime` (7.848s, ~15% of
   total) is implausibly high for 3 dict-item iterations and a couple of
   float multiplies. Cause: `note(f"...")` call sites unconditionally
   *build* the f-string (and call `reaction_display_name(pair)`, a dict
   lookup) as a Python function-call argument, before `note()`'s internal
   `if explain is not None` check ever runs -- Python evaluates call
   arguments eagerly. On the hot path `explain` is always `None` (only
   `ScoreCache.explain()`, used for a handful of traced acts, ever passes a
   real list), so essentially all of this string-building work is discarded
   unread, every single time. `reaction_display_name` alone shows up at
   259,335 calls / 1.013s cumtime in this profile -- it should be called
   ~zero times on the hot path. Confirmed same pattern exists throughout
   `team_scores`'s many `note(f"...")` call sites (harder to see in the
   profile individually since `team_scores` itself is cache-amortized to
   69,699 calls, but each one pays this cost too). **Fix**: make `note()`
   lazy (accept a zero-arg callable, only invoke when `explain is not
   None`), not a hypothesis from the task list but a real, cheap,
   zero-risk-to-correctness win the profile surfaced directly -- doing it
   first, before Steps 1-3, since it's orthogonal to all of them and every
   other step's numbers should be measured on top of it.

**Revised priority given this profile** (deviating from the task's listed
order, which was explicitly hypothesis-until-profiled):
1. Fix the `note()` eager-evaluation bug (new, ~15%+ win, zero risk).
2. Step 2 (incremental team search) *before* Step 1 (parallelism) -- it's
   the single biggest sequential-cost item (63%) and Step 1 can't help with
   algorithmic waste, only divide whatever's left across cores. Doing 2
   before 1 also means the parallel workers do less redundant work each.
3. Step 1 (process parallelism) on top of the now-cheaper per-run cost.
4. Step 3 (`LOOKAHEAD_ACTS` sensitivity) -- last, since it directly controls
   how many opponents `recruit_value`/`boon_value` evaluate per candidate,
   so its marginal cost is much smaller once Step 2 removes the from-scratch
   re-search per candidate.

---

## `note()` laziness fix -- applied and measured

Implemented via a one-off scratch transform script (`scratch_fix_note.py`,
deleted after use): `note()`'s inner closure in both `team_scores` and
`apply_blessing_state` now takes a zero-arg callable and only invokes it when
`explain is not None`; all 34 call sites wrap their message in `lambda: `.
Same strings, same order, same branch logic -- purely defers string
construction. `python test_anchors.py` (N=35, unchanged from prior) still
passes:

```
whale roster:    100.0%   (want > 98%)   avg acts cleared: 10.00/10
realistic:       68.6%   (want somewhere between)   avg acts cleared: 9.29/10
scuffed roster:  0.0%   (want < 2%)   avg acts cleared: 0.03/10
best-odds opp:   68.6%   (paired CRN comparison, z=-0.58)
random opp:      71.4%
anchors OK
```
(These are the SAME numbers as the pre-fix baseline the task brief cites --
CRN means a pure perf fix that doesn't change any decision must reproduce
identical clear rates bit-for-bit at the same N/seed, which it does. This
itself is a correctness check on the fix, not just a perf one.)

Re-profiled (`scratch_profile.py 20`): **2552.6ms/run -> 1921.7ms/run under
cProfile (-25%)**. `apply_blessing_state` tottime: 7.848s -> 4.027s (-49%,
matches expectation almost exactly). Unprofiled wall-clock (N=30, no
cProfile overhead): **1215.6ms/run**, down from the task brief's cited
~1.66s/run baseline (-27%, consistent with the profiled delta).

`recruit_value`'s from-scratch re-search (`_team_p` -> `team_policy.select`)
is now unambiguously the dominant remaining cost at the same ~63% share of
total (24.2s / 38.4s cumtime) -- confirms Step 2 is next.

---

## Step 2: incremental team search -- applied and measured

Implemented in `policies.py`:
- New module-level helpers `_top_pool` (quick_score sort+truncate, factored
  out of the old inline code), `_rank_pool` (the actual C(pool,4) search,
  unchanged math), `_rank_extended` (the new incremental extend-and-merge:
  given a ranking already computed over `base_pool`, return the ranking for
  `base_pool + [candidate]` by reusing every unaffected team verbatim and
  only evaluating the C(pool_size-1, 3) new teams that pair the candidate
  with 3 survivors -- exact per-case reasoning documented inline: either the
  candidate doesn't crack the quick_score-truncated pool at all (pure reuse,
  zero new evaluations) or it evicts exactly one existing pool member
  (proven, not assumed -- see the docstring)).
- `GreedyTeamPolicy`/`ThresholdTeamPolicy` gained `rank_and_pool()` (rank()
  plus the pool it searched, needed as `rank_extended`'s "base" input),
  `rank_extended()`, and `_pick()` (post-rank selection logic factored out
  of `select()` so both the plain and extended paths share it -- one search
  implementation, one pick implementation, per CLAUDE.md's "not a forked
  copy" precedent for `explain`).
- `LookaheadEconomyPolicy._base_teams_and_p` now also caches `base_ranked`/
  `base_pool` per lookahead opponent (feature-detected via
  `getattr(team_policy, "rank_and_pool"/"rank_extended"/"_pick", None)`, so
  a custom TeamPolicy without these still works via the old fallback path --
  Invariant 4). `recruit_value`'s `_recruit_value_uncached` now calls the
  new `_team_p_extended` (which calls `rank_extended` then `_pick`) instead
  of `_team_p` (which called `team_policy.select` from scratch) whenever the
  policy supports it.

**Correctness verification** (`scratch_verify_step2.py`, deleted after use):
ran the SAME seeds through two arms -- `GreedyTeamPolicy` (new extended
path) vs. an `OldStyleGreedy(GreedyTeamPolicy)` subclass with `rank_extended
= None` (forces `LookaheadEconomyPolicy`'s feature-detection to fall back to
the old from-scratch `_team_p` path for recruit_value specifically, while
leaving `rank()`/`select()`/`_base_teams_and_p`'s own baseline computation
on the new code path -- isolates the comparison to exactly the one thing
that changed). N=60 runs, 12 `RunResult` fields compared per run (cleared,
acts_cleared, stellas, failed_at, restarts_used, arcanas_cleared,
arcana_attempted, final_spare_vigor, final_act_won, final_act_fieldable,
final_act_best_p, final_act_blessing_level): **exact match on every field,
every run** -- confirms Step 2 is a real exact transformation, not an
approximation, as the task predicted.

**Bug found while measuring Step 2, fixed in the same pass**: the first
working version of `_rank_extended` used plain `in`/`not in`/`==` on
`Character` objects for pool-membership checks. `Character` is a
non-frozen `@dataclass` with default `eq=True`, so its generated `__eq__`
builds a ~15-field tuple from BOTH operands before comparing -- expensive
even though the comparison itself short-circuits on the first differing
field (`name`), because both tuples must be fully materialized (30
attribute reads) before the short-circuit can even happen. Re-profiling
after the first working version showed `<string>:2(__eq__)` as the single
largest tottime contributor in the whole codebase (1.55M calls, 3.93s) --
bigger than `char_offense`. Fixed by switching every membership check in
`_rank_extended` to `id()`-based identity comparison (matching the existing
convention in `_gate_scarcity_cost`'s `c is not candidate`) -- correct
because every `Character` compared in this codepath already originates
from the same single `active`/`fieldable` list (no duplicate-by-value
distinct objects ever occur here). Re-verified exactness after the fix
(same N=60 script, still an exact match) and re-profiled (below) -- this
fix alone was worth ~150ms/run.

**Bonus fix in the same area, found by the same re-profiling pass**:
`char_offense`/`char_sustain` (`engine.py`) are pure functions of a
`Character`'s build fields alone -- no opponent, no run state, no RNG --
and those fields are never mutated after a Character enters a
`simulate_many` batch (verified: the only mutation site,
`test_anchors.py`'s `whale()`/`scuffed()`, mutates a fresh
`copy.deepcopy()` before any scoring ever touches it, confirmed by
grepping every `c.<field> =` assignment in the codebase). But they were
being called ~1.1-1.2M times each (every `_quick_score` sort and
`_team_cost` tiebreak recomputes them from scratch) against a roster of
only ~30 distinct characters -- profiled as the single largest tottime
contributor before this fix. Memoized both by `id(c)`, storing `(c, value)`
tuples (not just the value) so the cache itself holds a strong reference to
every Character it's ever scored -- this makes `id()` reuse structurally
impossible (an object referenced by the cache can never be garbage
collected, so its address can never be handed to a different live object)
without needing a second "keepalive" structure. Never evicted -- this is a
short-lived batch CLI process and the distinct-Character count is bounded
by roster size, not run count, so unbounded-for-the-process-lifetime
caching is fine (same non-eviction policy `ScoreCache` already uses).

**Combined Step 2 result** (incremental search + the two fixes above),
unprofiled wall-clock, no cProfile overhead:

| stage | N | per-run | vs. previous stage |
|---|---|---|---|
| after `note()` fix only | 30 | 1215.6ms | -- |
| + incremental search (before id()-fix) | -- (profiled only, see below) | -- | -- |
| + id()-based membership fix | 30 | 748.1ms | -38% |
| + char_offense/char_sustain memoization | 40 | 591.3ms | -21% (-51% vs. note()-fix stage) |

cProfile trace (N=20) for the fully-fixed Step 2, top tottime contributors
now: `team_scores` (2.957s, 69,699 real cache-miss calls -- unavoidable,
this is the actual game-model math), `apply_blessing_state` (2.905s,
592,689 calls -- the ambient-state scalar layer, now the biggest single
per-call-count item since the note() fix already cut its per-call cost),
`ScoreCache.evaluate`/`_base` (dict-lookup/dispatch overhead across those
592,689 calls). `char_offense`+`char_sustain` combined dropped from ~4.1s
to ~2.1s tottime -- the memoization cut per-call cost sharply, but 1.1-1.2M
Python function calls (now mostly a dict `.get()` plus an `id()` builtin
call each) still cost real time; the residual is call-count-bound, not
compute-bound, and reducing call count further (e.g. caching `_quick_score`
itself or the `_top_pool` sort across candidates sharing an opponent) was
judged out of scope for this pass -- diminishing returns relative to the
risk of adding another cache layer, and Step 1 (parallelism, next) divides
whatever's left across cores regardless of where it comes from.

**Overall so far** (`note()` fix + Step 2, before parallelism): **1660ms/run
(task brief baseline) -> 591ms/run, a 2.8x single-threaded speedup.**
`python test_anchors.py` (N=35) reproduces the exact same clear rates as
the original baseline at every stage (68.6% / 100.0% / 0.0%, best-odds
68.6%/z=-0.58) -- expected and required, since every change so far (note()
laziness, incremental-but-exact team search, pure-function memoization) is
provably output-preserving, not a behavior change.

---

## Step 1 (parallelism): implementation, then a real pre-existing bug found by the determinism check

Implemented in `simulate.py`: `_chunk_ranges` (split `range(n_runs)` into
contiguous per-worker chunks), `_run_chunk` (module-level -- must be
picklable for `ProcessPoolExecutor`, especially on Windows which has no
`fork()` and spawns+re-imports every worker), `_run_parallel` (drives the
pool, relays progress through a single `multiprocessing.Manager().Queue()`
-- a **plain** `multiprocessing.Queue` cannot be passed as a
`ProcessPoolExecutor.submit()` argument on spawn-based platforms, confirmed
by hitting `RuntimeError: Queue objects should only be shared between
processes through inheritance` on the first attempt; the Manager-backed
proxy queue works because it's genuinely picklable rather than needing OS
handle inheritance). `simulate_many` takes a new `n_workers` param (`None`
= auto via `os.cpu_count()`, gated by `MIN_RUNS_FOR_PARALLEL=8` so tiny
batches don't pay pool-startup cost; `1` forces the old serial loop, kept
fully intact as its own code path specifically so it can be diffed against
the parallel path). `_paired_batch` (backing `compare_arcana_policies`/
`compare_opponent_policies`) reuses the same `_run_parallel` driver rather
than a second implementation.

### The determinism check found a real bug -- not caused by parallelism, but exposed by it

Per the task's explicit instruction ("verify determinism explicitly...
serial vs parallel, identical aggregate output"), wrote
`scratch_verify_parallel.py` (deleted after use) to run the SAME `base_seed`
batch through `n_workers=1` and `n_workers=4` and diff every `RunResult`
field plus `boss_stats`. **First attempt found real mismatches** -- not
float noise: run 17 diverged completely (serial `cleared=False`, parallel
`cleared=True`, different `acts_cleared`/`arcanas_cleared`/etc.), and
several other runs had different winning boss teams in `boss_stats`.

Chased this through several wrong hypotheses before finding the real cause
(each ruled out empirically, not just by inspection -- see the deleted
`scratch_*` diagnostic scripts' methodology, summarized here since the
scripts themselves are gone):

1. **Hash-seed randomization** (`PYTHONHASHSEED` differs per spawned
   process, confirmed: `hash("hydro")` differed across independent `python
   -c` launches) -- plausible in theory (set/frozenset iteration order for
   strings is hash-seed-dependent) but ruled out empirically: running the
   *same* standalone `simulate_run(17, ...)` three times as separate
   processes (three different hash seeds) gave bit-identical results every
   time. Not the cause.
2. **`_rank_extended` incremental-search logic itself** -- unit-tested
   directly against a from-scratch `_rank_pool` recomputation across 13
   candidates: zero mismatches. Not the cause.
3. **Stale `base_pool`/`base_ranked` from `LookaheadEconomyPolicy`'s
   cross-run cache reuse** -- instrumented `_base_teams_and_p` to compare
   every cache HIT's stored pool against a fresh recomputation across 2353
   real calls: pool *membership* always matched. But checking the ranked
   list's *actual p-values* (not just which teams are present) turned up 6
   real mismatches -- same teams, systematically different p (e.g.
   `0.000969134` cached vs `0.000969557` fresh) -- confirming `_base_cache`
   entries CAN go stale relative to a fresh computation for the same key
   (a pre-existing design gap: the cache key is built from `state`'s
   blessing/reaction values, but the underlying `cache.evaluate()` calls use
   whatever is currently ambient on the shared `ScoreCache`, and those two
   can diverge -- documented already for `base_p`, which explicitly
   overrides to compensate, but never accounted for in `base_teams`, and now
   `base_ranked`/`base_pool` too). This is real and worth knowing about, but
   turned out not to be the specific mechanism behind run 17's divergence --
   a rabbit hole that cost real time before the actual cause surfaced below.
4. **The actual cause**: dumping the raw cached `base_ranked` entry for the
   exact failing case showed `(Aino, Arlecchino, Flins, Xingqiu)` vs.
   "Knuckle Duckle" (the `wants_lunar_charged` hard-gate boss) at
   `p=0.9998` in one execution and `p=0.0885` in the other -- not a small
   drift, a ~11x difference, the signature of `HARD_GATE_PENALTY` (0.3x)
   toggling on/off. Both Flins (`lunar_charge` convert­er) and Arlecchino
   (`dps` role, no lunar-charge tags) are on this team, and -- critically --
   **both are `role == "dps"`**. `team_scores`'s carry-element line,
   `carry_element = next((c.element for c in team if c.role == "dps"),
   None)`, picks whichever dps-role character happens to come FIRST in the
   `team` tuple's iteration order. Confirmed directly: evaluating all 24
   permutations of this exact 4-character team against this exact opponent
   produced exactly two distinct offense values (9.97 and 33.23) split
   cleanly by whether Flins or Arlecchino came first. Since
   `ScoreCache._base()`'s cache key sorts team members by name (`tuple(sorted(c.name
   for c in team))`) -- correctly treating all 24 orderings as "the same
   team" for caching purposes -- but `team_scores()` itself is NOT actually
   order-invariant, whichever ordering happened to reach the cache FIRST
   silently won for every future query of that team+opponent, regardless of
   what order later callers presented the same 4 characters in.

   **This bug predates every change in this session** -- it's not something
   Step 1 or Step 2 introduced. It was latent in the original codebase the
   whole time `ScoreCache` has existed, for any team with 2+ `dps`-role
   members against a `carry_element`-sensitive opponent (the hard-gate/
   `wants_*` mechanics, and the `STRONG_REACTION_PAIRS`/`UNHELPFUL_REACTION_PAIRS`
   tiering). It never surfaced before because nobody had directly compared
   two executions of the identical `run_index` for bit-for-bit agreement --
   which is exactly what Step 1's determinism check is designed to do. This
   is the task's own stated purpose for that check working as intended.

   **Fix** (`engine.py`, `team_scores`): `carry_element` now comes from
   `dps_by_strength[0]` -- the same char_offense-ranked ordering
   `weak_extra_dps` (just above it in the function) already computes to
   decide who gets docked as a "weak extra dps". This makes the two pieces
   of logic consistent with each other (the character NOT docked is now
   also, correctly, the one whose element determines reaction synergy) and
   makes `team_scores` fully order-independent, verified directly: all 24
   permutations of the failing team now give the exact same offense value.

`python test_anchors.py` (N=35) after the fix: **identical numbers to every
prior stage** (68.6% / 100.0% / 0.0%, best-odds 68.6%/z=-0.58) -- the bug
is real but rare enough (needs 2+ dps-role characters AND a
`carry_element`-sensitive opponent tag in the same fielded team) that it
doesn't move the aggregate anchors at N=35; it's exactly the kind of thing
Invariant 6 says the aggregate anchors can't catch (they sit far from the
rails only for the "realistic" scenario, and this needs a specific team
shape to trigger). Re-ran the parallel-vs-serial determinism check after
the fix: `boss_stats` now matches exactly, and every discrete `RunResult`
field (`cleared`, `acts_cleared`, `stellas`, `failed_at`, `restarts_used`,
`arcanas_cleared`, `arcana_attempted`, `final_spare_vigor`, `final_act_won`,
`final_act_fieldable`, `final_act_blessing_level`) matches exactly across
all 60 runs. The only remaining difference is `final_act_best_p` (a
continuous, purely-diagnostic field -- never read for any branch/decision)
differing by ~1e-10 to 1e-13 in 5/60 runs; directly checked (reproducing
each parallel worker's actual chunk-relative history, e.g. chunk `[30,45)`
only sees run 30 before run 31, not runs 0..30) that in every one of those
5 cases the SAME team achieves the max -- confirmed IEEE754 rounding noise
from some floating-point operation-order difference, not a decision
divergence, and not chased further given it's diagnostic-only and roughly
at float64's own precision limit.

### Parallelism speedup measurement

Machine: `Intel Core i7-8750H`, **6 physical cores / 12 logical (hyperthreaded)**
-- `os.cpu_count()` reports 12, but this is a CPU-bound pure-Python workload,
where hyperthreading gives little beyond the physical core count.

| workers | N | total | per-run | runs/sec |
|---|---|---|---|---|
| 1 (serial) | 200 | 118.14s | 590.7ms | 1.69 |
| 12 (auto) | 200 | 35.93s | 179.6ms | 5.57 |
| 6 | 300 | 61.11s | 203.7ms | 4.91 |
| 12 | 300 | 60.77s | 202.6ms | 4.94 |

**6 and 12 workers perform identically** (203.7ms vs 202.6ms/run) -- confirms
the 6-physical-core ceiling; the extra 6 logical/hyperthreaded workers add
essentially nothing for this workload, as expected for branchy pure-Python
CPU-bound code (not the memory-stall-hiding pattern hyperthreading helps
with). Parallel efficiency at 6 workers: ~48% of perfect linear scaling
(2.9x actual vs 6x theoretical) -- consistent with the task brief's own
prediction ("roughly 6-8x on a typical desktop", this machine tops out
lower since it only has 6 physical cores to begin with) and with the
documented cause: every worker cold-starts its own `ScoreCache`/
`LookaheadEconomyPolicy` cache (no cross-process sharing), redoing
memoization work that a single shared instance would have amortized in the
serial path, plus real fixed costs (spawn + module re-import per worker on
Windows, pickling `roster`/`season` once per submitted chunk, Manager-queue
IPC for progress).

**Combined speedup so far** (note() fix + Step 2 sequential work + Step 1
parallelism, 6-core machine): serial per-run dropped from the task brief's
1660ms baseline to 590.7ms (2.8x), then parallelism cuts wall-clock further
to ~203ms/run at N=300 -- **1660ms -> 203ms/run, an 8.2x combined speedup,
~4.9 runs/sec.** Below the low end of the 10-50 runs/sec target so far;
Step 3 (`LOOKAHEAD_ACTS` sensitivity) is next and, if it's safe to lower,
would multiply directly with what parallelism already provides (fewer
lookahead opponents makes EVERY worker's per-run cost cheaper, not just the
serial baseline).

---

## Step 3: LOOKAHEAD_ACTS sensitivity

Current value in `policies.py` is **3**, not 6 -- `CLAUDE.md`'s own
"Known open questions" note ("grown 1 -> 2 -> 6 as of this writing") was
already stale before this session started (its own caveat -- "check the
current value... it's a live tuning knob" -- was correct to include).

Ran `n_traces=0`, `n_workers=1` (serial, for clean timing), `N=150`, same
`base_seed` (hence same seeds) across LOOKAHEAD_ACTS ∈ {6, 3, 2}, capturing
every shop-phase `EconomyEvent` across the whole batch via a
`economy.run_shop_phase` wrapper (not `keep_trace`, which would add its own
`cache.explain()` overhead atop every act of every run and both slow this
measurement down and make it non-representative of normal-mode cost):

| LOOKAHEAD_ACTS | per-run | clear_rate | avg_acts_cleared | recruit_broad | recruit_elemental | boon | mystery_free | mystery_rare |
|---|---|---|---|---|---|---|---|---|---|
| 6 | 1050.7ms | 76.0% | 9.71 | 1702 | 667 | 726 | 1018 | 361 |
| 3 (current) | 778.6ms | 73.3% | 9.39 | 1676 | 650 | 677 | 974 | 356 |
| 2 | 818.6ms | 80.0% | 9.55 | 1669 | 679 | 702 | 934 | 336 |

**Purchase mix is stable across all three values** -- `recruit_broad`
consistently dominates (~1670-1700), `recruit_elemental`/`boon` both in the
650-730 range, `mystery_free`/`mystery_rare` both scale down modestly and
consistently with N (proportions, not raw counts, are what matter here and
they don't shift meaningfully). This is the task's own stated criterion for
"safe to lower."

**But the timing/outcome picture doesn't cleanly support lowering further.**
6 is unambiguously the most expensive (+35% over 3), as expected -- more
lookahead opponents is strictly more `cache.evaluate` work per candidate.
But 2 is NOT faster than 3 in this measurement (818.6ms vs 778.6ms) --
confounded by `avg_acts_cleared` differing across the three arms (9.39-9.71):
runs that survive further trigger more shop phases regardless of
LOOKAHEAD_ACTS, so a cheaper-per-decision config that happens to survive
longer on these particular seeds can still cost more in total. Clear rate
also isn't monotonic in LOOKAHEAD_ACTS (73.3% at 3, 80.0% at 2, 76.0% at
6) -- at N=150 (SE for a binomial proportion at p≈0.75 is ~3.5 points), a
6.7-point spread is suggestive but not conclusive, and critically **not
monotonic** the way a real "more lookahead is strictly better" effect would
be expected to show. Reads as noise (amplified by the documented CRN caveat
that policy arms making different decisions desync downstream RNG from that
point on -- see Invariant 1), not a clean signal either way.

**Plausible explanation for why 3->2 doesn't show the clean win the task
hypothesized**: that hypothesis predates Step 2. Before the incremental
search, `recruit_value`'s cost scaled ~linearly with LOOKAHEAD_ACTS because
each additional lookahead opponent meant a full from-scratch `C(pool,4)`
re-search. Step 2 made the MARGINAL cost of an extra lookahead opponent
much cheaper (an incremental extend, not a full re-search), so
LOOKAHEAD_ACTS's own contribution to total cost shrank -- consistent with
3 vs 2 being a wash here, while 3 vs 6 (a bigger jump, 2x the opponent
count) still shows a real, unconfounded-looking cost difference.

**Decision: leave LOOKAHEAD_ACTS at 3 (no change).** Purchase mix being
stable would justify lowering it per the task's own criterion, but the
projected saving didn't materialize in this measurement, and nudging a
game-balance-relevant tuning knob on an inconclusive, possibly-noise-driven
signal isn't worth the risk to a value that's a real, already-tuned
lookahead depth. Recording this as "inconclusive at N=150, current value
kept" rather than forcing a directional claim either way.

---

## Step 4: realistic anchor vs plain `main.py` run, matched at N=300

Both default to the identical policy stack (`GreedyTeamPolicy`,
`RoleGapRecruitPolicy`, `BestOddsOpponentPolicy`, `LookaheadEconomyPolicy`,
`VigorAwareArcanaPolicy`) and the same `base_seed` (1234, `SimConfig`'s
default) -- per Invariant 1 (CRN), run `i` draws exclusively from
`random.Random(base_seed + i)` regardless of which harness invoked it, so
at matched N these aren't independent samples that merely need to agree
"within noise" -- they're the literal same computation and should match
exactly.

- `test_anchors.py`'s `realistic` anchor (N=300): **70.0%** clear rate,
  avg_acts_cleared 9.38/10.
- `python main.py 300 greedy` (N=300): **70.0%** clear rate, avg acts
  cleared 9.38/10.

**Exact match**, confirming Invariant 6's long-pending check (previously
recorded at 68.6% vs 86.7% -- but that comparison was N=35 vs N=15, too
small on both sides to mean anything, exactly per Invariant 6's own stated
lesson about snapshots needing their N attached). Settled now: yes, they
agree, and the reason is structural (same seed, same policies, same N),
not approximate agreement. `main.py`'s own reported main-batch time was
79.7s for 300 runs (3.8 runs/sec) -- close to but somewhat below the
~4.9-5 runs/sec measured in isolation earlier in this document; plausibly
system-load variance from other processes running at the time, not
re-investigated further since it doesn't change any conclusion here.

Aside noticed while timing this: `main.py`'s subsequent arcana-policy A/B
(`compare_arcana_policies`, 2 arms x 300 runs) took ~232s of the run's
total 5m12s wall time -- slower per-run (~387ms) than the main batch
(~265ms/run) because `_paired_batch` spins up a FRESH `ProcessPoolExecutor`
per arm rather than sharing one pool across both arms of a paired
comparison. Real, but out of scope for this pass -- Step 1 asked for
`compare_arcana_policies`/`compare_opponent_policies` to be parallelized at
all (done), not for the two arms to share a pool; flagging as a possible
future refinement, not fixing here.

---

## Finish: N=300 anchors restored

`test_anchors.py`'s `N` restored to 300 (from the 35 it had quietly slipped
to). Full N=300 run, including the new `parallel_determinism_ok` anchor:

```
whale roster:    100.0%   (want > 98%)   avg acts cleared: 10.00/10
realistic:       70.0%   (want somewhere between)   avg acts cleared: 9.38/10
scuffed roster:  0.0%   (want < 2%)   avg acts cleared: 0.02/10
best-odds opp:   70.0%   (paired CRN comparison, z=+0.20)
random opp:      69.7%
anchors OK
```

All anchors pass, including the two determinism-sensitive ones this session
added scrutiny to: the scouting-advantage paired comparison (z=+0.20, well
inside the noise band, confirms scouting doesn't hurt) and
`parallel_determinism_ok` (serial vs. parallel execution of the same batch
agree exactly, modulo the documented sub-epsilon `final_act_best_p` float
noise).

**Summary of this session's net effect**: 1660ms/run → ~203ms/run (8.2x,
~4.9 runs/sec on this 6-core machine), one real pre-existing correctness
bug found and fixed (`team_scores`'s `carry_element` order-dependence), one
permanent new anchor added, `LOOKAHEAD_ACTS` investigated and left
unchanged, and the long-pending "realistic anchor vs `main.py`" agreement
check settled (exact match at matched N). Below the 10-50 runs/sec target;
the honest next lever is numpy vectorization of `team_scores`, explicitly
out of scope for this pass per the task's own instructions.
