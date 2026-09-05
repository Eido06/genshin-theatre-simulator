"""Monte Carlo run loop.

CRN discipline: run i draws exclusively from random.Random(cfg.base_seed + i).
Any two configurations compared at the same run index therefore see the same
recruitment offers and the same fight rolls (as long as they consume RNG in
the same order), which makes A/B differences low-variance.

Vertical-slice failure model: a lost fight ends the run (max_restarts=0).
The retry/rewind machinery hooks in at the marked spot later.
"""

from __future__ import annotations

import math
import os
import queue
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import Manager

from economy import run_shop_phase
from engine import ScoreCache, season_reaction_pairs
from models import Act, Character, EconomyEvent, EconomyState, Opponent, Season, SimConfig
from policies import (ArcanaPolicy, BestOddsOpponentPolicy, EconomyPolicy,
                      LookaheadEconomyPolicy, NeverArcanaPolicy, OpponentPolicy, RandomOpponentPolicy,
                      RecruitPolicy, TeamPolicy, VigorAwareArcanaPolicy)

VIGOR_MAX = 2

# Step 1 (parallelism): runs are independent by construction -- run i draws
# exclusively from random.Random(cfg.base_seed + i) (Invariant 1) -- so
# splitting a batch across worker processes by run_index is an EXACT
# transformation, not an approximation, as long as (a) each worker gets its
# own fresh ScoreCache/policy instances (no cross-process shared mutable
# state -- processes don't share memory, so this is automatic, just noting
# it), and (b) results are reassembled in run_index order before any
# run_index-order-sensitive aggregation (best_run/representative_run
# selection, boss_stats) happens. Below this many runs, ProcessPoolExecutor's
# own startup cost (worse on Windows, which has no fork() and must spawn +
# re-import every worker) isn't worth paying -- falls back to the plain
# serial loop, which also remains the one always used for very small N (a
# handful of anchor-test runs, quick debug batches) and is kept as a fully
# separate, always-available code path specifically so serial-vs-parallel
# output can be diffed for the determinism check below.
MIN_RUNS_FOR_PARALLEL = 8

# Round 4: batches at the current per-run cost can run long enough that "is
# this actually progressing?" isn't obvious. Lightweight, dependency-free
# in-place progress bar for the run loops below (simulate_many,
# compare_arcana_policies) -- deliberately no external dep (this project has
# none). isatty-gated: a real terminal gets live updates; piped/redirected
# output (this project's own background test runs, log files) gets none, so
# it doesn't fill with \r control characters that only render correctly in a
# live terminal.
_PROGRESS_WIDTH = 30
_PROGRESS_UPDATES = 200   # ~this many redraws over a batch, regardless of N


def _print_progress(current: int, total: int, label: str = "") -> None:
    if not sys.stdout.isatty() or total <= 0:
        return
    frac = min(1.0, current / total)
    filled = int(_PROGRESS_WIDTH * frac)
    bar = "#" * filled + "-" * (_PROGRESS_WIDTH - filled)
    suffix = f" {label}" if label else ""
    sys.stdout.write(f"\r  [{bar}] {current}/{total}{suffix}   ")
    sys.stdout.flush()
    if current >= total:
        sys.stdout.write("\n")


def _progress_step(total: int) -> int:
    return max(1, total // _PROGRESS_UPDATES)

# Diagnostic-only labeling thresholds (not balance constants, see
# CLAUDE.md Invariant 2 -- these classify trace output, they don't change
# any simulated outcome). A fieldable pool of N characters admits C(N,4)
# distinct teams; at N=5 that's already just 5 ("who sits out"), so 5 or
# fewer is treated as "forced" for a policy with no bar concept (e.g.
# GreedyTeamPolicy) -- there was essentially no real choice to have a
# preference about.
FORCED_TEAM_THRESHOLD = 5

# For a bar-based policy (e.g. ThresholdTeamPolicy), "forced" instead means
# no available team cleared the bar at all (round 3, P2) -- pool size isn't
# the right signal there, since a 6-team pool with none of them clearing
# 0.85 is exactly as forced as a 2-team pool. LIMITED_POOL_THRESHOLD covers
# the remaining case: the bar WAS cleared, but with too few fieldable
# characters for P0's cost-minimization to have had much room to operate.
LIMITED_POOL_THRESHOLD = 8


def draw_opponents(act: Act, rng: random.Random, n: int) -> list[Opponent]:
    """Weighted sample without replacement of up to n opponents from the
    act's pool -- the candidates presented for this attempt."""
    pool = list(act.opponents)
    if len(pool) <= n:
        return pool
    weights = [o.weight for o in pool]
    chosen = []
    for _ in range(n):
        total = sum(weights)
        r = rng.random() * total
        upto = 0.0
        for i, w in enumerate(weights):
            upto += w
            if upto >= r:
                chosen.append(pool.pop(i))
                weights.pop(i)
                break
    return chosen


def _fill_selection_diagnostics(act_trace: "ActTrace", team: tuple[Character, ...],
                                available: list[Character], active: list[Character],
                                vigor: dict[str, int], opponent: Opponent,
                                team_policy: TeamPolicy, cache: ScoreCache) -> None:
    """Populate the selection-legibility fields on a trace entry: was this
    team chosen on merit or just what was left? Pure post-hoc computation
    over state the run loop already decided -- no RNG, no influence on the
    run itself, so calling this anywhere relative to the RNG draws above is
    safe for CRN. candidate_team_count/runner_up_* need the policy to expose
    rank() (currently only GreedyTeamPolicy); other policies still get
    fieldable_count/exhausted/forced (using pool size as the fallback
    constraint signal) and the selected team's own decomposition."""
    act_trace.fieldable_count = len(available)
    act_trace.exhausted = tuple(c.name for c in active if vigor[c.name] == 0)
    act_trace.score_explain = cache.explain(team, opponent)[4]

    rank_fn = getattr(team_policy, "rank", None)
    if rank_fn is None:
        act_trace.selection_state = "forced" if len(available) <= FORCED_TEAM_THRESHOLD else "chosen"
        return

    ranked = rank_fn(available, opponent, cache)
    act_trace.candidate_team_count = len(ranked)
    bar = getattr(team_policy, "bar", None)
    if bar is not None:
        # bar-based policy: forced means no available team cleared the bar
        # at all, not "the pool was small" -- see LIMITED_POOL_THRESHOLD's
        # docstring above for the second case this distinguishes.
        best_p = ranked[0][0]
        if best_p < bar:
            act_trace.selection_state = "forced"
        elif len(available) < LIMITED_POOL_THRESHOLD:
            act_trace.selection_state = "limited"
        else:
            act_trace.selection_state = "chosen"
    else:
        act_trace.selection_state = "forced" if len(ranked) <= FORCED_TEAM_THRESHOLD else "chosen"

    selected_names = frozenset(c.name for c in team)
    for p_r, t_r in ranked:
        if frozenset(c.name for c in t_r) != selected_names:
            act_trace.runner_up_team = tuple(c.name for c in t_r)
            act_trace.runner_up_p = p_r
            act_trace.runner_up_explain = cache.explain(t_r, opponent)[4]
            break


@dataclass
class ActTrace:
    act_index: int
    act_name: str
    opponent_name: str
    team: tuple[str, ...]
    p_win: float
    offense_ratio: float
    survival_ratio: float
    won: bool
    stella: bool
    attempts: int = 1
    # capped offense credit actually used in the survival-fight ratio
    # (Invariant 3/SURVIVAL_OFFENSE_FLOOR/FULL_AT) -- None outside a survival
    # fight, where offense_ratio itself is uncapped and used directly. Printing
    # bare offense_ratio on a survival fight reliably reads as a scoring bug
    # (high offense, low p) since the fight doesn't actually credit all of it --
    # see engine._resolve_probability's docstring and analytics._format_ratios.
    off_credit: float | None = None
    is_arcana: bool = False   # a Lunar Arcana attempt, not a main-sequence act
    # economy state after this act's shop phase (only meaningful when won, not an arcana entry)
    flowers_after: int = 0
    blessing_level_after: int = 0
    reaction_levels_after: dict[frozenset[str], int] = field(default_factory=dict)
    economy_events: list[EconomyEvent] = field(default_factory=list)
    # selection-legibility diagnostics (Phase 1: "why this team, not availability") --
    # populated only for keep_trace=True acts, never consumes RNG, never influences the
    # actual decision. candidate_team_count/runner_up_* are only populated when the
    # team_policy exposes a rank() method (currently GreedyTeamPolicy/ThresholdTeamPolicy).
    fieldable_count: int = 0
    exhausted: tuple[str, ...] = ()          # active roster members with 0 vigor left, pre-fight
    candidate_team_count: int = 0            # distinct teams the policy actually searched
    # "forced": no policy-acceptable team was really available (pool-size-constrained for a
    # policy with no bar concept, or -- round 3, P2 -- no available team cleared the bar for one
    # that does); "limited": bar-based policy cleared the bar but with too few fieldable
    # characters for cost-minimization to have much room; "chosen": a real preference was exercised.
    selection_state: str = "chosen"
    score_explain: list[str] = field(default_factory=list)       # selected team's decomposition
    runner_up_team: tuple[str, ...] = ()
    runner_up_p: float = 0.0
    runner_up_explain: list[str] = field(default_factory=list)


@dataclass
class RunResult:
    run_index: int
    cleared: bool
    acts_cleared: int
    stellas: int
    failed_at: int | None            # act index of the loss, if any
    restarts_used: int = 0
    arcanas_cleared: int = 0
    arcana_attempted: bool = False   # round 3, P1: True if this run attempted at least one
                                      # Arcana Challenge (win or lose) -- lets summarize() report
                                      # clear rate conditioned on arcana attempted vs skipped
    final_spare_vigor: int = 0       # sum of remaining vigor across the roster at the point
                                      # the run concludes (cleared or failed) -- diagnostic only
    final_flowers: int = 0           # Fantasia Flowers on hand at the point the run concludes --
                                      # diagnostic only, same "cheap, always-populated" spirit as
                                      # final_spare_vigor. Flowers never carry over between runs, so
                                      # a rising average here across a batch is a hoarding signal
                                      # (CLAUDE.md Invariant 5): the economy policy is finding nothing
                                      # worth buying, not spending conservatively on purpose.
    # round 3, P5: cheap, always-populated (not keep_trace-gated) snapshot of the state the
    # season's LAST act was actually faced with, and whether it was won -- lets summarize()
    # correlate the act-10 bottleneck against blessing level / roster quality across the WHOLE
    # batch, not just the handful of keep_trace runs. None/0 if the run never reached that act
    # (ran out of vigor earlier, or failed an earlier act). Round 4 (R4): fieldable_count was
    # replaced with best_p (the best achievable team's win probability, via team_policy.rank()
    # when available) -- raw body count doesn't discriminate (a run can scrape through on 6
    # fieldable or fail on 9; WHO is left is what matters), whereas best_p is a direct, cheap
    # proxy for exactly that.
    final_act_won: bool | None = None
    final_act_fieldable: int = 0
    final_act_best_p: float = 0.0
    final_act_blessing_level: int = 0
    # Round 5: the opponent actually fought each main act, in act order --
    # cheap (opponent.name is already computed, no extra RNG), always
    # populated (not keep_trace-gated), so a paired A/B can tell whether an
    # OpponentPolicy swap actually changed any decision at a given run_index
    # without needing a full kept trace on every run. See
    # compare_opponent_policies' diverged_fn.
    opponent_choices: tuple[str, ...] = ()
    trace: list[ActTrace] = field(default_factory=list)

    @property
    def cleared_clean(self) -> bool:
        return self.cleared and self.restarts_used == 0


def simulate_run(run_index: int, roster: list[Character], season: Season,
                 cfg: SimConfig, team_policy: TeamPolicy,
                 recruit_policy: RecruitPolicy, cache: ScoreCache,
                 opponent_policy: OpponentPolicy | None = None,
                 economy_policy: EconomyPolicy | None = None,
                 arcana_policy: ArcanaPolicy | None = None,
                 boss_stats: dict[int, Counter] | None = None,
                 keep_trace: bool = False) -> RunResult:
    opponent_policy = opponent_policy or BestOddsOpponentPolicy()
    economy_policy = economy_policy or LookaheadEconomyPolicy()
    arcana_policy = arcana_policy or VigorAwareArcanaPolicy()
    rng = random.Random(cfg.base_seed + run_index)

    by_name = {c.name: c for c in roster}
    opening = [by_name[n] for n in season.opening_characters if n in by_name]
    bench = [c for c in roster if c not in opening]

    active: list[Character] = list(opening)
    vigor: dict[str, int] = {c.name: VIGOR_MAX for c in active}
    unrecruited: list[Character] = sorted(bench, key=lambda c: c.name)  # stable order for CRN
    cleared_arcana: set[str] = set()
    # a challenge may be attempted once, then re-attempted at a later
    # act-break up to cfg.arcana_max_restarts more times -- separate from
    # max_restarts (the instant, same-attempt reroll budget below), and
    # each attempt here (unlike an instant reroll) costs its own fresh vigor
    arcana_attempts: dict[str, int] = {}

    # Blessing Level has a static component (account owns more characters
    # than the season requires) plus a dynamic per-run component that grows
    # as boons get bought in the shop phase below.
    static_blessing = cfg.economy.blessing_per_extra_roster_slot * max(0, len(roster) - season.min_cast)
    econ_state = EconomyState(flowers=cfg.economy.start_flowers, rerolls=cfg.economy.start_rerolls,
                              blessing_level=static_blessing,
                              reaction_levels={pair: 0 for pair in season_reaction_pairs(season)})

    result = RunResult(run_index=run_index, cleared=False, acts_cleared=0,
                       stellas=0, failed_at=None)

    for act in season.acts:
        # boons bought after clearing a previous act apply starting here --
        # never retroactively to the act that funded them.
        cache.set_blessing_state(econ_state.blessing_level, econ_state.reaction_levels)

        # computed here (not just after the fight, as before) so the actual
        # fielding decision and opponent scouting below can both be
        # scarcity-aware (round 4, R1) -- purely a function of act.index and
        # season.acts, so moving it earlier doesn't change its value.
        remaining_acts = [a for a in season.acts if a.index > act.index]

        available = [c for c in active if vigor[c.name] > 0]
        is_final_act = act is season.acts[-1]
        if is_final_act:
            result.final_act_fieldable = len(available)
            result.final_act_blessing_level = econ_state.blessing_level
        if len(available) < 4:
            result.failed_at = act.index          # ran dry: vigor bankruptcy
            result.final_spare_vigor = sum(vigor.values())
            result.final_flowers = econ_state.flowers
            if is_final_act:
                result.final_act_won = False
            return result

        options = draw_opponents(act, rng, cfg.opponent_choices)
        opponent = opponent_policy.choose(options, act, available, team_policy, cache, remaining_acts)
        result.opponent_choices += (opponent.name,)

        team = team_policy.select(available, opponent, cache, remaining_acts)
        p, stella, off_r, sus_r, off_credit = cache.evaluate(team, opponent)
        if is_final_act:
            # round 4 (R4): the BEST achievable team's p, not just whichever
            # team got selected -- a cost-minimizing policy (ThresholdTeamPolicy)
            # may field a cheaper, lower-p team than the best available one,
            # so using the selected team's own p here would conflate "what
            # was chosen" with "what was possible."
            rank_fn = getattr(team_policy, "rank", None)
            result.final_act_best_p = (rank_fn(available, opponent, cache)[0][0]
                                       if rank_fn is not None else p)

        # restart loop: re-attempt the same battle event with fresh RNG
        # ("different RNG at first" -- swap to replayed draws if rates run hot)
        attempts = 1
        won = rng.random() < p
        while not won and attempts <= cfg.max_restarts:
            attempts += 1
            result.restarts_used += 1
            won = rng.random() < p

        act_trace = None
        if keep_trace:
            act_trace = ActTrace(act.index, act.name, opponent.name,
                                 tuple(c.name for c in team),
                                 p, off_r, sus_r, won, stella and won,
                                 attempts, off_credit=off_credit)
            _fill_selection_diagnostics(act_trace, team, available, active, vigor,
                                        opponent, team_policy, cache)
            result.trace.append(act_trace)
        if is_final_act:
            result.final_act_won = won
        if not won:
            # --- rewind-to-checkpoint machinery hooks in here later ---
            result.failed_at = act.index
            result.final_spare_vigor = sum(vigor.values())
            result.final_flowers = econ_state.flowers
            return result

        for c in team:
            vigor[c.name] -= 1
        result.acts_cleared += 1
        if stella:
            result.stellas += 1
        if act.is_boss and boss_stats is not None:
            boss_stats.setdefault(act.index, Counter())[tuple(c.name for c in team)] += 1

        # Act 10 is the final act -- once it's cleared, the theater run is
        # over. There is no lobby after it: no more Arcana attempts (they're
        # available only up through the break before the last act, per the
        # user's confirmed timing) and no more shop phase, since any
        # Fantasia Flowers earned here could never be spent on anything.
        if remaining_acts:
            # optional Lunar Arcana attempts: unlocked after a specific act,
            # attemptable through the break before the final act, cost real
            # vigor (win or lose) the same as a normal fight -- checked
            # before the shop phase so recruiting can react if an attempt
            # eats into the vigor buffer.
            for challenge in season.arcana:
                if (challenge.name in cleared_arcana or act.index < challenge.unlock_after_act
                        or arcana_attempts.get(challenge.name, 0) > cfg.arcana_max_restarts):
                    continue
                other_pending = sum(1 for c in season.arcana
                                   if c.name != challenge.name and c.name not in cleared_arcana)
                fielded = arcana_policy.decide(challenge, active, vigor, remaining_acts,
                                               cfg.max_restarts, team_policy, cache,
                                               other_pending_arcana=other_pending,
                                               arcana_max_restarts=cfg.arcana_max_restarts)
                if fielded is None:
                    continue
                result.arcana_attempted = True
                arcana_attempts[challenge.name] = arcana_attempts.get(challenge.name, 0) + 1
                p_arc, _, off_arc, sus_arc, off_credit_arc = cache.evaluate(fielded, challenge)
                arc_attempts = 1
                won_arc = rng.random() < p_arc
                while not won_arc and arc_attempts <= cfg.max_restarts:
                    arc_attempts += 1
                    result.restarts_used += 1
                    won_arc = rng.random() < p_arc
                for c in fielded:
                    vigor[c.name] -= 1
                if won_arc:
                    cleared_arcana.add(challenge.name)
                    result.arcanas_cleared += 1
                if keep_trace:
                    result.trace.append(ActTrace(act.index, challenge.name, challenge.name,
                                                 tuple(c.name for c in fielded),
                                                 p_arc, off_arc, sus_arc, won_arc, False,
                                                 arc_attempts, is_arcana=True,
                                                 off_credit=off_credit_arc))

            # between-act shop phase: earn Fantasia Flowers, spend them on
            # recruiting / Wondrous Boons / Mystery Caches
            econ_state.flowers += cfg.economy.flowers_per_act_clear
            events = run_shop_phase(rng, cfg.economy, season, econ_state, active, vigor, VIGOR_MAX,
                                    unrecruited, remaining_acts, economy_policy, team_policy,
                                    recruit_policy, cache)
            if keep_trace:
                act_trace.economy_events = events

        if keep_trace:
            # reflects current state even on the final act (no shop phase
            # ran, nothing changed) rather than defaulting to a misleading 0
            act_trace.flowers_after = econ_state.flowers
            act_trace.blessing_level_after = econ_state.blessing_level
            act_trace.reaction_levels_after = dict(econ_state.reaction_levels)

    result.cleared = True
    result.final_spare_vigor = sum(vigor.values())
    result.final_flowers = econ_state.flowers
    return result


@dataclass
class SimulationOutput:
    results: list[RunResult]
    # Step 1 (parallelism): scoped to just the best_run/representative_run
    # re-simulation below, not the whole batch -- under the parallel path
    # there's no single cache spanning all n_runs (each worker built its
    # own, already discarded when its chunk finished), and the serial path
    # now matches that scoping too (a fresh cache, not the batch-spanning
    # one) so the two paths behave identically rather than one carrying a
    # warm cache into the re-simulation and the other not. `len(cache._cache)`
    # (main.py's diagnostic print) therefore now reports a small, ~2-runs'
    # worth number regardless of n_runs or worker count -- it stopped being
    # a proxy for "how much of the batch got cached" and is not meant to be
    # read as one anymore.
    cache: ScoreCache
    boss_stats: dict[int, Counter]      # act.index -> Counter of winning teams
    best_run: RunResult                 # the single best-performing run, fully traced
    representative_run: RunResult       # a typical run, fully traced -- see _representative_run_index


def _run_rank_key(r: RunResult) -> tuple:
    """Higher is better: cleared, then both arcanas, then more stellas, then
    further, then fewer restarts."""
    return (r.cleared, r.arcanas_cleared, r.stellas, r.acts_cleared, -r.restarts_used)


def _representative_run_index(results: list[RunResult]) -> int:
    """Round 3, P3: best_run's ranking (_run_rank_key above) explicitly
    prefers more arcanas cleared, more stellas, further progress -- exactly
    the traits of a run that got there on favorable rolls, not necessarily
    good policy decisions. CLAUDE.md calls the traced output "the only real
    validation channel" for eyeballing whether team choices look sane, so a
    systematically-lucky trace is the least informative one to read for that
    purpose. This picks a typical run instead: the median by acts_cleared
    among clean (no-restart) runs, falling back to the full population if no
    run happened to be clean. Ties at the median broken by run_index for
    determinism."""
    pool = [r for r in results if r.restarts_used == 0] or results
    pool = sorted(pool, key=lambda r: (r.acts_cleared, r.run_index))
    return pool[len(pool) // 2].run_index


def _chunk_ranges(n_runs: int, n_chunks: int) -> list[range]:
    """Split range(n_runs) into up to n_chunks CONTIGUOUS ranges (a few get
    one extra run if n_runs doesn't divide evenly) -- one chunk per worker.
    Contiguous, not striped/round-robin: each worker's own ScoreCache and
    LookaheadEconomyPolicy memoization (both instantiated fresh per worker,
    see _run_chunk) get to actually accumulate hits across a chunk's acts/
    opponents instead of every worker touching a scattered sample of the
    whole run space -- CLAUDE.md already documents recruiting as the
    dominant cache-invalidating event, so keeping nearby run indices (which
    tend to reach similar acts/recruit states under CRN) on the same worker
    plays to that cache's strength rather than against it."""
    n_chunks = max(1, min(n_chunks, n_runs))
    base, rem = divmod(n_runs, n_chunks)
    ranges = []
    start = 0
    for k in range(n_chunks):
        size = base + (1 if k < rem else 0)
        ranges.append(range(start, start + size))
        start += size
    return ranges


def _run_chunk(roster: list[Character], season: Season, cfg: SimConfig,
               team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
               opponent_policy: OpponentPolicy, economy_policy: EconomyPolicy,
               arcana_policy: ArcanaPolicy, run_indices: range, n_traces: int,
               progress_queue
               ) -> tuple[list[RunResult], dict[int, Counter]]:
    """Worker entry point for parallel simulate_many/_paired_batch -- must be
    a module-level function (not a closure) so it's picklable for
    ProcessPoolExecutor, which matters especially on Windows: there's no
    fork(), so every worker process is spawned fresh and re-imports this
    module rather than inheriting the parent's memory, and the submitted
    callable + its arguments must survive that pickle/unpickle round trip.
    Runs its assigned contiguous run_indices sequentially against a single
    ScoreCache local to this worker/process (each worker gets its own --
    see CLAUDE.md on why hit rates and memory both change under
    parallelism, not just wall time), reporting one `progress_queue.put(1)`
    per completed run so the parent can drive a single progress bar --
    workers never touch stdout themselves, avoiding interleaved output
    across processes."""
    cache = ScoreCache(season, cfg)
    boss_stats: dict[int, Counter] = {}
    results = []
    for i in run_indices:
        results.append(simulate_run(i, roster, season, cfg, team_policy, recruit_policy, cache,
                                    opponent_policy=opponent_policy, economy_policy=economy_policy,
                                    arcana_policy=arcana_policy, boss_stats=boss_stats,
                                    keep_trace=(i < n_traces)))
        if progress_queue is not None:
            progress_queue.put(1)
    return results, boss_stats


def _run_parallel(roster: list[Character], season: Season, cfg: SimConfig,
                  team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
                  opponent_policy: OpponentPolicy, economy_policy: EconomyPolicy,
                  arcana_policy: ArcanaPolicy, n_traces: int, progress_label: str,
                  n_workers: int) -> tuple[list[RunResult], dict[int, Counter]]:
    """Drives a batch of cfg.n_runs runs across n_workers processes, each
    handling one contiguous chunk (see _chunk_ranges/_run_chunk). Results
    are gathered chunk-by-chunk in the SAME order chunks were submitted
    (`[f.result() for f in futures]`, not `as_completed`) -- chunks are
    already contiguous and increasing by construction, so concatenating in
    submission order reproduces the exact run_index-ascending order the
    serial loop would have produced; the explicit re-sort below is a cheap
    belt-and-suspenders check, not load-bearing. Progress is relayed
    through a single Manager-backed Queue proxy that every worker's
    _run_chunk puts one item onto per completed run -- this process (the
    only one that ever calls _print_progress) is the "single writer" stdout
    requires. A plain multiprocessing.Queue can't be passed as a task
    argument to ProcessPoolExecutor.submit() on spawn-based platforms
    (Windows always; assert_spawning fails with "Queue objects should only
    be shared between processes through inheritance") -- a Manager queue is
    a proxy object that's genuinely picklable (it references a separate
    manager server process instead of needing OS-level handle inheritance),
    which is exactly what submit()'s normal pickling path needs."""
    ranges = _chunk_ranges(cfg.n_runs, n_workers)
    with Manager() as manager, ProcessPoolExecutor(max_workers=len(ranges)) as executor:
        progress_queue = manager.Queue()
        futures = [executor.submit(_run_chunk, roster, season, cfg, team_policy, recruit_policy,
                                   opponent_policy, economy_policy, arcana_policy, r, n_traces,
                                   progress_queue)
                  for r in ranges]
        completed = 0
        step = _progress_step(cfg.n_runs)
        while completed < cfg.n_runs and not all(f.done() for f in futures):
            try:
                progress_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            completed += 1
            if completed % step == 0 or completed == cfg.n_runs:
                _print_progress(completed, cfg.n_runs, progress_label)
        # drain any remaining progress items already queued by a chunk that
        # finished between the loop's last check and its exit
        while completed < cfg.n_runs:
            try:
                progress_queue.get_nowait()
            except queue.Empty:
                break
            completed += 1
        _print_progress(cfg.n_runs, cfg.n_runs, progress_label)
        chunk_outputs = [f.result() for f in futures]

    results: list[RunResult] = []
    boss_stats: dict[int, Counter] = {}
    for chunk_results, chunk_boss_stats in chunk_outputs:
        results.extend(chunk_results)
        for idx, counter in chunk_boss_stats.items():
            boss_stats.setdefault(idx, Counter()).update(counter)
    results.sort(key=lambda r: r.run_index)
    return results, boss_stats


def simulate_many(roster: list[Character], season: Season, cfg: SimConfig,
                  team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
                  opponent_policy: OpponentPolicy | None = None,
                  economy_policy: EconomyPolicy | None = None,
                  arcana_policy: ArcanaPolicy | None = None,
                  n_traces: int = 3, progress_label: str = "",
                  n_workers: int | None = None) -> SimulationOutput:
    """`n_workers`: None (default) auto-detects via os.cpu_count() and uses
    it whenever cfg.n_runs is large enough to be worth ProcessPoolExecutor's
    startup cost (see MIN_RUNS_FOR_PARALLEL); pass 1 to force the plain
    serial loop (e.g. for the parallel-vs-serial determinism check, or a
    small debug batch). Splitting by run_index is an EXACT transformation
    under CRN (Invariant 1), not an approximation -- see the MIN_RUNS_FOR_
    PARALLEL comment above simulate.py's imports."""
    opponent_policy = opponent_policy or BestOddsOpponentPolicy()
    economy_policy = economy_policy or LookaheadEconomyPolicy()
    arcana_policy = arcana_policy or VigorAwareArcanaPolicy()

    workers = n_workers if n_workers is not None else (os.cpu_count() or 1)
    if workers > 1 and cfg.n_runs >= max(2 * workers, MIN_RUNS_FOR_PARALLEL):
        results, boss_stats = _run_parallel(roster, season, cfg, team_policy, recruit_policy,
                                            opponent_policy, economy_policy, arcana_policy,
                                            n_traces, progress_label, workers)
    else:
        cache = ScoreCache(season, cfg)
        boss_stats = {}
        results = []
        step = _progress_step(cfg.n_runs)
        for i in range(cfg.n_runs):
            results.append(simulate_run(i, roster, season, cfg, team_policy,
                                        recruit_policy, cache,
                                        opponent_policy=opponent_policy,
                                        economy_policy=economy_policy,
                                        arcana_policy=arcana_policy,
                                        boss_stats=boss_stats,
                                        keep_trace=(i < n_traces)))
            if (i + 1) % step == 0 or i + 1 == cfg.n_runs:
                _print_progress(i + 1, cfg.n_runs, progress_label)

    best = max(results, key=_run_rank_key)
    representative_index = _representative_run_index(results)
    # re-run deterministically (same seed, same policies) just to capture the
    # full trace -- boss_stats is omitted here to avoid double-counting.
    # Fresh cache: under the parallel path there's no one batch-spanning
    # cache to reuse (each worker had its own, already discarded), so this
    # is deliberately scoped to just these two re-simulations regardless of
    # which path built `results` -- see SimulationOutput.cache's docstring.
    cache = ScoreCache(season, cfg)
    best_run = simulate_run(best.run_index, roster, season, cfg, team_policy,
                            recruit_policy, cache, opponent_policy=opponent_policy,
                            economy_policy=economy_policy, arcana_policy=arcana_policy,
                            keep_trace=True)
    representative_run = simulate_run(representative_index, roster, season, cfg, team_policy,
                                      recruit_policy, cache, opponent_policy=opponent_policy,
                                      economy_policy=economy_policy, arcana_policy=arcana_policy,
                                      keep_trace=True)

    return SimulationOutput(results=results, cache=cache, boss_stats=boss_stats,
                            best_run=best_run, representative_run=representative_run)


def _paired_batch(roster: list[Character], season: Season, cfg: SimConfig,
                  team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
                  opponent_policy: OpponentPolicy, economy_policy: EconomyPolicy,
                  arcana_policy: ArcanaPolicy, label: str,
                  n_workers: int | None = None) -> list[RunResult]:
    """One CRN arm of a paired A/B comparison: run i (for i in range(cfg.n_runs))
    always draws from random.Random(cfg.base_seed + i), so this arm and any
    other arm run with the SAME cfg.base_seed are directly comparable run-
    by-run (Invariant 1) -- that pairing is what compare_arcana_policies and
    compare_opponent_policies below are built on. Fresh ScoreCache per arm;
    correctness doesn't depend on sharing one (see LookaheadEconomyPolicy's
    cache keys), but keeping arms fully independent removes any need to
    reason about it. Step 1: reuses the exact same parallel driver as
    simulate_many (n_traces=0 -- no keep_trace here, so no traces to gather;
    boss_stats is likewise irrelevant for a paired comparison and discarded)
    rather than a second, forked parallelization -- this was, per the task
    brief, costing MORE than the main batch (two full extra batches on top
    of it), so it needed Step 1 at least as much as simulate_many did."""
    workers = n_workers if n_workers is not None else (os.cpu_count() or 1)
    if workers > 1 and cfg.n_runs >= max(2 * workers, MIN_RUNS_FOR_PARALLEL):
        results, _boss_stats = _run_parallel(roster, season, cfg, team_policy, recruit_policy,
                                             opponent_policy, economy_policy, arcana_policy,
                                             n_traces=0, progress_label=label, n_workers=workers)
        return results
    cache = ScoreCache(season, cfg)
    step = _progress_step(cfg.n_runs)
    results = []
    for i in range(cfg.n_runs):
        results.append(simulate_run(i, roster, season, cfg, team_policy, recruit_policy, cache,
                                    opponent_policy=opponent_policy, economy_policy=economy_policy,
                                    arcana_policy=arcana_policy, keep_trace=False))
        if (i + 1) % step == 0 or i + 1 == cfg.n_runs:
            _print_progress(i + 1, cfg.n_runs, label)
    return results


def _exact_mcnemar_p(only_a: int, only_b: int) -> float | None:
    """Exact two-sided McNemar p-value on the discordant pairs (only_a vs
    only_b), i.e. the probability under a fair (p=0.5) binomial of a split at
    least as lopsided as the one observed. None when there are zero
    discordant pairs -- see _paired_clear_summary's docstring for why that's
    "no information," not a p-value of 1.0.

    This is the fix for the round-5 bug: the old report judged significance
    by n_diverged/n (decisions that differed at all), which buries a small
    but UNANIMOUS discordant split -- e.g. 0-vs-11 -- behind a "low power"
    warning even though 11 independent coin flips landing the same way is
    about as clean a signal as a paired test produces (exact p ~= 0.001).
    The right denominator for power is the discordant count and how lopsided
    it is, not how many of the n runs happened to diverge at all. A 6-vs-5
    split at the SAME discordant count is genuinely inconclusive (p ~= 1.0)
    and should still read as one."""
    n = only_a + only_b
    if n == 0:
        return None
    m = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(m + 1)) * (0.5 ** n)
    return min(1.0, 2.0 * tail)


def _paired_clear_summary(label_a: str, results_a: list[RunResult],
                          label_b: str, results_b: list[RunResult],
                          diverged) -> dict:
    """`diverged(a, b) -> bool`: did the two arms actually make a different
    DECISION at this run index (not just a different outcome)? Required, not
    defaulted -- what counts as "a different decision" is specific to which
    policy the two arms actually differ on (see compare_arcana_policies'/
    compare_opponent_policies' call sites), and silently falling back to
    "outcomes differ" would just be `n_discordant` again under a different
    name, defeating the point.

    Under CRN (Invariant 1), any run index where `diverged` is False is
    byte-identical between arms by construction -- same seed, same policy
    decisions -- so it carries zero information about which policy is
    better. `n_diverged` is the real sample size behind this comparison;
    `n` (the run count) is not. Round 5: this replaced a version that based
    mean_diff/z_score on ALL n runs, which is misleading whenever most of
    them agree by construction -- e.g. an arcana A/B where only ~3-6 of 15
    runs ever attempted a challenge printed `z=+0.00` in a way that read as
    a confident null, when the real story was "12 of 15 pairs carried no
    information at all."

    `z_score` is McNemar's test on the DISCORDANT OUTCOME pairs only (only_a
    cleared xor only_b cleared) -- the standard paired-binary significance
    test, and the statistically correct read of "which arm wins more often
    when they actually disagree." None when there are zero discordant
    pairs: there is nothing to test, and a bare 0.0 there previously read as
    "confirmed no effect" rather than "no data." Callers deciding pass/fail
    should test z_score (treating None as "can't conclude anything," not as
    a pass) against a significance threshold, NOT compare the two
    clear_rate fields with a bare >=/<= -- see the historical false-failure
    this caused, still noted in compare_opponent_policies' docstring.

    `p_value` (round 5, second bug) is `_exact_mcnemar_p`'s exact two-sided
    binomial p-value on the same discordant pairs -- the normal-approximation
    `z_score` is marginal at the discordant counts this project's batches
    typically produce (single digits to low tens), and the exact test costs
    nothing to compute. This is what significance should actually be judged
    against, NOT `n_diverged / n`: a report that warned "low power" whenever
    `n_diverged` was a small fraction of `n` buried a real, unanimous 11/11
    discordant split (exact p ~= 0.001) behind a warning meant for a
    genuinely inconclusive 6-vs-5 split at the very same `n_diverged` -- see
    docs/history.md's 2026-08-10 entry. `n_diverged` is still worth reporting
    (it's the comparison's real *scope* -- how much of the batch this
    decision ever touched at all) -- it's just not a power/significance
    signal on its own."""
    n = len(results_a)
    paired = list(zip(results_a, results_b))
    only_a = sum(1 for a, b in paired if a.cleared and not b.cleared)
    only_b = sum(1 for a, b in paired if b.cleared and not a.cleared)
    n_discordant = only_a + only_b
    n_diverged = sum(1 for a, b in paired if diverged(a, b))
    return {
        "n": n,
        "n_diverged": n_diverged,
        f"clear_rate_{label_a}": sum(a.cleared for a, _ in paired) / n,
        f"clear_rate_{label_b}": sum(b.cleared for _, b in paired) / n,
        f"runs_only_{label_a}_cleared": only_a,
        f"runs_only_{label_b}_cleared": only_b,
        "runs_agree": n - n_discordant,
        "p_value": _exact_mcnemar_p(only_a, only_b),
        "mean_diff": (only_a - only_b) / n,
        "z_score": ((only_a - only_b) / (n_discordant ** 0.5) if n_discordant > 0 else None),
    }


def compare_arcana_policies(roster: list[Character], season: Season, cfg: SimConfig,
                            team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
                            opponent_policy: OpponentPolicy | None = None,
                            n_workers: int | None = None) -> dict:
    """Round 4 (R4): paired-CRN A/B between VigorAwareArcanaPolicy and a
    never-attempt baseline, same seeds for both arms -- the only version of
    "should I attempt arcana at all?" that isn't confounded. A same-batch
    attempted-vs-skipped clear-rate split (the round 3 approach this
    replaces) compares runs that differ in more than just the arcana
    decision: which runs happen to attempt is itself a function of roster
    strength (spare vigor), so "attempted" runs were already the stronger
    runs before arcana was ever factored in."""
    opponent_policy = opponent_policy or BestOddsOpponentPolicy()
    with_arcana = _paired_batch(roster, season, cfg, team_policy, recruit_policy, opponent_policy,
                                LookaheadEconomyPolicy(), VigorAwareArcanaPolicy(), "arcana=vigor_aware",
                                n_workers)
    without_arcana = _paired_batch(roster, season, cfg, team_policy, recruit_policy, opponent_policy,
                                   LookaheadEconomyPolicy(), NeverArcanaPolicy(), "arcana=never",
                                   n_workers)
    # NeverArcanaPolicy always declines, so the two arms make a different
    # decision at a given run index exactly when the with_arcana arm chose
    # to attempt at least one challenge -- arcana_attempted already flags
    # that (see RunResult).
    return _paired_clear_summary("with_arcana", with_arcana, "without_arcana", without_arcana,
                                 diverged=lambda a, b: a.arcana_attempted or b.arcana_attempted)


def compare_opponent_policies(roster: list[Character], season: Season, cfg: SimConfig,
                              team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
                              n_workers: int | None = None) -> dict:
    """Round 4: paired-CRN A/B between BestOddsOpponentPolicy (scouting) and
    RandomOpponentPolicy (no scouting), same seeds both arms. This backs
    test_anchors.py's scouting anchor. The anchor's earlier implementation
    ran each arm as a fully independent, unpaired batch (even across several
    seeds) and looked like it was failing for real (~2-3pt gap, consistent
    across seeds) -- a proper paired comparison at N=400 settled it as pure
    noise (z=-0.18, "only X cleared" counts nearly balanced 15 vs 16). CRN
    (Invariant 1) exists specifically to make this kind of A/B low-variance;
    the independent-samples version wasn't using it, so it needed far more
    runs than this one does for the same statistical power -- it doesn't
    cancel out the shared, run-index-specific variance (how favorable a
    given seed's shop/recruit RNG happened to be) the way pairing does."""
    with_scouting = _paired_batch(roster, season, cfg, team_policy, recruit_policy,
                                  BestOddsOpponentPolicy(), LookaheadEconomyPolicy(),
                                  VigorAwareArcanaPolicy(), "opponent=best_odds", n_workers)
    without_scouting = _paired_batch(roster, season, cfg, team_policy, recruit_policy,
                                     RandomOpponentPolicy(), LookaheadEconomyPolicy(),
                                     VigorAwareArcanaPolicy(), "opponent=random", n_workers)
    # The two arms make a different decision at a given run index exactly
    # when they fought a different opponent at some act -- RandomOpponentPolicy
    # never consumes RNG in choose() (see its docstring), so this can't be
    # confused with the arms merely drifting out of RNG sync.
    return _paired_clear_summary("best_odds", with_scouting, "random", without_scouting,
                                 diverged=lambda a, b: a.opponent_choices != b.opponent_choices)
