"""Sanity anchors. If these fail, the difficulty derivation or the logistic
steepness is broken -- fix the model, not the test.

Run: python test_anchors.py
"""

from __future__ import annotations

import copy
import random

from economy import apply_purchase, draw_event_slot
from engine import season_reaction_pairs, team_scores
from models import (BoonOption, Character, EconomyState, EventSlot, Opponent,
                    SimConfig, load_roster, load_season)
from policies import GreedyTeamPolicy, RoleGapRecruitPolicy, _quick_score
from simulate import RunResult, _paired_clear_summary, compare_opponent_policies, simulate_many
from analytics import SIGNIFICANCE_ALPHA, format_paired_comparison, summarize

N = 300

# Step 1 (process parallelism, 2026-08-09): separate, smaller N than the
# main anchors -- this check runs the SAME batch twice (serial + parallel),
# so it pays roughly 1.something x N's cost rather than N's; kept just large
# enough to exercise multiple runs per worker chunk at PARALLEL_CHECK_WORKERS.
PARALLEL_CHECK_N = 24
PARALLEL_CHECK_WORKERS = 4

# Round 4 (scouting-anchor investigation): one-tailed 95% significance
# threshold for the paired scouting comparison -- see scouting_advantage's
# docstring for why a bare point-estimate inequality doesn't work here.
SCOUTING_Z_FAIL_THRESHOLD = -1.645

# Round 4, R5: the whale/scuffed clear-rate anchors sit at the rails (100%/0%),
# which can't detect a regression that moves the model the wrong way without
# crossing the 98%/10% pass/fail bound. `run_summary` returns the full
# summary dict (not just clear_rate) so main() can print avg_acts_cleared
# alongside the pass/fail as a graded, non-saturating signal.
def run_summary(roster, season, opponent_policy=None, label="") -> dict:
    cfg = SimConfig(n_runs=N)
    output = simulate_many(roster, season, cfg, GreedyTeamPolicy(),
                           RoleGapRecruitPolicy(),
                           opponent_policy=opponent_policy, n_traces=0,
                           progress_label=label)
    return summarize(output.results, season)


def clear_rate(roster, season, opponent_policy=None, label="") -> float:
    return run_summary(roster, season, opponent_policy, label)["clear_rate"]


# Round 4, R5/investigation: the scouting anchor (best_odds >= random_opp)
# used to run each arm as a fully independent, unpaired batch -- even
# averaged over 3 seeds, that looked like a real, consistent ~2-3pt deficit
# for best_odds. A PAIRED comparison (simulate.compare_opponent_policies,
# same run indices both arms -- exactly what CRN/Invariant 1 exists to
# enable) at N=400 settled it conclusively as noise (z=-0.18, "only X
# cleared" counts nearly balanced 15 vs 16). But pairing alone isn't the
# whole fix: a SECOND bug surfaced immediately after -- comparing the two
# raw clear-rate point estimates with a bare >= still "failed" at N=35
# (68.6% vs 71.4%), because if the true rates are equal, a bare point-
# estimate comparison has ~50% odds of landing on either side on any given
# sample, REGARDLESS of N (more runs shrinks the typical gap's size, not the
# frequency of a coin-flip landing the "wrong" way). main() below tests
# `z_score` against a significance threshold instead of comparing the rates
# directly -- see _paired_clear_summary's docstring in simulate.py.
def scouting_advantage(roster, season) -> dict:
    """Paired comparison for BestOddsOpponentPolicy vs RandomOpponentPolicy
    -- see simulate._paired_clear_summary for the returned dict's shape."""
    cfg = SimConfig(n_runs=N)
    return compare_opponent_policies(roster, season, cfg, GreedyTeamPolicy(), RoleGapRecruitPolicy())


def whale(roster):
    """Everyone maxed: the ceiling case."""
    out = copy.deepcopy(roster)
    for c in out:
        c.level = 90
        c.talent_avg = 10.0
        c.constellation = 6
        c.weapon_quality = 1.0
        c.build_rv = 1.3
        c.main_stat_weight = 1.0
        c.set_quality = 1.0
        c.er_ok = True
        if c.crit_value is not None:
            c.crit_value = 2.4
    return out


def scuffed(roster):
    """Bare-minimum account: everyone at the weak end."""
    out = copy.deepcopy(roster)
    for c in out:
        c.level = 70
        c.talent_avg = 6.0
        c.constellation = 0
        c.weapon_quality = 0.5
        c.build_rv = 0.5
        c.set_quality = 0.7
        if c.crit_value is not None:
            c.crit_value = 1.4
    return out


def _mk(name, element, role, tags=None, **kw) -> Character:
    base = dict(level=90, talent_avg=8.0, weapon_quality=0.9, build_rv=0.9, rarity=5)
    base.update(kw)
    return Character(name=name, element=element, role=role, tags=tags or [], **base)


def lunar_charge_gate_ok() -> bool:
    """Round-3 addendum P8a (verified against a real-game source: only
    Ineffa/Columbina/Flins have the Moonsign Benediction passive that
    actually converts Electro-Charged into Lunar-Charged). A LONE
    LUNAR_CHARGE_TAG ('converter') is NOT enough by itself anymore --
    confirmed by the user, it needs an enabler alongside the carry (e.g.
    Aino) or a second converter. So the base gate now requires the
    converter to be backed up, and a full stack (2 converters + an
    enabler, e.g. "Aino + Flins + Ineffa") scores higher still."""
    cfg = SimConfig()
    opp = Opponent(name="anchor-test", enemy_level=90, total_hp=3.0, tags=[])
    carry = _mk("AnchorCarry", "electro", "dps", tags=["on_field"], crit_value=2.0)
    converter = _mk("AnchorConverter", "hydro", "subdps", tags=["lunar_charge"])
    converter2 = _mk("AnchorConverter2", "hydro", "subdps", tags=["lunar_charge"])
    enabler = _mk("AnchorEnabler", "hydro", "subdps", tags=["lunar_charge_enabler"])
    support = _mk("AnchorSupport", "anemo", "support")
    healer = _mk("AnchorHealer", "geo", "healer")

    off_lone_converter, *_ = team_scores((carry, converter, support, healer), opp, cfg)
    off_converter_enabler, *_ = team_scores((carry, converter, enabler, healer), opp, cfg)
    off_two_converters, *_ = team_scores((carry, converter, converter2, healer), opp, cfg)
    off_full_stack, *_ = team_scores((carry, converter, converter2, enabler), opp, cfg)

    return (off_converter_enabler > off_lone_converter and
            off_two_converters > off_lone_converter and
            off_full_stack > off_two_converters)


def wants_lunar_charged_gate_ok() -> bool:
    """Round-3 addendum P8b: Knuckle Duckle (act 3) is 'very, very difficult'
    without Lunar-Charged specifically -- plain hydro+electro presence (an
    unstacked lone converter, or no converter at all) must NOT be enough to
    avoid the penalty; only an actually-active Lunar-Charged team (stacked
    converter+backup) should."""
    cfg = SimConfig()
    opp = Opponent(name="anchor-test", enemy_level=90, total_hp=3.0, tags=["wants_lunar_charged"])
    carry = _mk("AnchorCarry", "electro", "dps", tags=["on_field"], crit_value=2.0)
    converter = _mk("AnchorConverter", "hydro", "subdps", tags=["lunar_charge"])
    enabler = _mk("AnchorEnabler", "hydro", "subdps", tags=["lunar_charge_enabler"])
    plain_hydro = _mk("AnchorPlainHydro", "hydro", "subdps")
    support = _mk("AnchorSupport", "anemo", "support")
    healer = _mk("AnchorHealer", "geo", "healer")

    off_no_lunar, *_ = team_scores((carry, plain_hydro, support, healer), opp, cfg)
    off_unstacked, *_ = team_scores((carry, converter, support, healer), opp, cfg)
    off_stacked, *_ = team_scores((carry, converter, enabler, healer), opp, cfg)

    return off_stacked > off_no_lunar and off_stacked > off_unstacked


def boon_purchase_resolves_at_purchase_time_ok() -> bool:
    """Round-3 addendum P7: a boon's target reaction level must be resolved
    fresh from live state at purchase time, not trusted from the draw-time
    snapshot baked into the BoonOption. Simulates the pre-P9 failure mode
    directly -- two purchases against the same stale "-> Lv.1" option (as if
    drawn once, before either purchase happened) must still advance the
    level twice (L0 -> L1 -> L2), not silently no-op the second one. P9's
    redraw-after-every-pick loop already prevents this from happening via
    two cards in the *same* panel, but apply_purchase should be correct on
    its own regardless."""
    pair = frozenset({"hydro", "electro"})
    econ = SimConfig().economy
    state = EconomyState(flowers=1000, rerolls=0, reaction_levels={pair: 0})
    stale_opt = BoonOption(label="stale", reaction_pair=pair, reaction_level_after=1)
    slot = EventSlot(kind="boon", cost=econ.cost_boon, boon_options=(stale_opt,))
    rng = random.Random(0)
    recruit_policy = RoleGapRecruitPolicy()
    apply_purchase(slot, 0, state, [], {}, 2, [], [], recruit_policy, None, rng, econ)
    apply_purchase(slot, 0, state, [], {}, 2, [], [], recruit_policy, None, rng, econ)
    return state.reaction_levels[pair] == 2


def no_generic_boon_drawn_ok() -> bool:
    """Round 4, R8: confirmed by the user -- every Wondrous Boon in the real
    game names a specific reaction; there is no generic-buff boon card.
    Verifies (a) every drawn BoonOption always carries a real season reaction
    pair, well short of the cap, and (b) once every reaction is already at
    reaction_max_level, the "boon" kind is never drawn at all (rather than
    showing an empty, unpurchasable card)."""
    season = load_season("data/season.json")
    econ = SimConfig().economy
    pairs = set(season_reaction_pairs(season))
    rng = random.Random(0)

    fresh_state = EconomyState(flowers=1000, rerolls=0, reaction_levels={p: 0 for p in pairs})
    for _ in range(200):
        slot = draw_event_slot(rng, econ, season, fresh_state, [])
        for opt in slot.boon_options:
            if opt.reaction_pair not in pairs:
                return False

    maxed_state = EconomyState(flowers=1000, rerolls=0,
                               reaction_levels={p: econ.reaction_max_level for p in pairs})
    for _ in range(200):
        slot = draw_event_slot(rng, econ, season, maxed_state, [])
        if slot.kind == "boon":
            return False
    return True


def quick_score_synergy_boost_ok() -> bool:
    """Phase 2a: a support with a team-composition-locked bonus
    (buff_elements or the cryo_res_shred tag) must not be pruned out of
    GreedyTeamPolicy's candidate search purely by raw individual power --
    verified on the real roster that Chevreuse/Citlali rank just past
    CANDIDATE_POOL=10 without this boost, so their bonus almost never gets
    the chance to be evaluated once the fieldable pool is much above 10."""
    opp = Opponent(name="anchor-test", enemy_level=90, total_hp=3.0, objective="dps", tags=[])
    plain = _mk("AnchorPlainSupport", "anemo", "support")
    element_locked = _mk("AnchorLockedSupport", "anemo", "support", buff_elements=["pyro", "electro"])
    reaction_gated = _mk("AnchorGatedSupport", "cryo", "support", tags=["cryo_res_shred"])

    return (_quick_score(element_locked, opp) > _quick_score(plain, opp) and
            _quick_score(reaction_gated, opp) > _quick_score(plain, opp))


def parallel_determinism_ok(roster, season) -> bool:
    """Step 1 (process parallelism, 2026-08-09): splitting a batch across
    worker processes by run_index is an EXACT transformation under CRN
    (Invariant 1), not an approximation -- run i always draws from
    random.Random(cfg.base_seed + i) regardless of which process handles it
    -- see simulate.py's MIN_RUNS_FOR_PARALLEL comment. This runs the SAME
    base_seed batch both serially (n_workers=1) and in parallel
    (n_workers=PARALLEL_CHECK_WORKERS) and checks every RunResult field plus
    boss_stats agree exactly, with a small epsilon reserved only for
    final_act_best_p (a continuous, purely-diagnostic field that never
    drives a branch/decision) -- direct investigation (see
    docs/perf_scratch_2026-08-09.md) confirmed residual sub-1e-9
    differences there come from IEEE754 operation-order rounding noise on
    the SAME winning team, not a different decision, so a bare == there
    would make this anchor flaky for no real reason.

    This exact check is what caught a real, pre-existing (not
    parallelism-introduced) bug during development: team_scores()'s
    carry_element used to be picked via `next(c.element for c in team if
    c.role == "dps")` -- order-dependent for any team with 2+ dps-role
    characters, since ScoreCache caches by sorted (order-independent) team
    names but team_scores() itself was not actually order-invariant. Fixed
    by deriving carry_element from the same char_offense-ranked ordering
    weak_extra_dps already computes. Left as a permanent anchor rather than
    a one-off check since nothing else in this suite verifies that
    team_scores() is order-independent, and a future change could
    reintroduce the same class of bug elsewhere."""
    cfg = SimConfig(n_runs=PARALLEL_CHECK_N)
    team_policy = GreedyTeamPolicy()
    recruit_policy = RoleGapRecruitPolicy()
    out_serial = simulate_many(roster, season, cfg, team_policy, recruit_policy,
                               n_traces=0, progress_label="determinism(serial)", n_workers=1)
    out_parallel = simulate_many(roster, season, cfg, team_policy, recruit_policy,
                                 n_traces=0, progress_label="determinism(parallel)",
                                 n_workers=PARALLEL_CHECK_WORKERS)

    exact_fields = ["run_index", "cleared", "acts_cleared", "stellas", "failed_at",
                   "restarts_used", "arcanas_cleared", "arcana_attempted",
                   "final_spare_vigor", "final_flowers", "final_act_won", "final_act_fieldable",
                   "final_act_blessing_level", "opponent_choices"]
    if len(out_serial.results) != len(out_parallel.results):
        return False
    for rs, rp in zip(out_serial.results, out_parallel.results):
        if any(getattr(rs, f) != getattr(rp, f) for f in exact_fields):
            return False
        if abs(rs.final_act_best_p - rp.final_act_best_p) > 1e-6:
            return False
    return out_serial.boss_stats == out_parallel.boss_stats


def paired_comparison_significance_ok() -> bool:
    """Round 5 (2026-08-10) addendum: guards against the low-divergence-
    warning bug the arcana measurement surfaced. The old warning was based
    on n_diverged/n (what fraction of the batch made a different DECISION at
    all); the real power signal is the discordant-pair count (only_a vs
    only_b -- outcome divergence, a subset of decision divergence) and how
    lopsided it is, via simulate._exact_mcnemar_p. A real run produced 52/500
    diverged, 11 discordant, UNANIMOUS (0 only_a, 11 only_b) -- exact
    p ~= 0.001, a decisive result the old n_diverged/n=10.4% heuristic
    reported as "low statistical power. Treat it as inconclusive." This
    builds two synthetic paired batches with the SAME discordant count (11)
    at the SAME n_diverged (11, via a diverged() that only fires on outcome
    divergence, so n_diverged == n_discordant here by construction) but
    different splits: unanimous (0-vs-11, matching the real measurement)
    must NOT print the low-significance warning; a 6-vs-5 split at the same
    counts must."""
    def _pair(i: int, a_cleared: bool, b_cleared: bool) -> tuple[RunResult, RunResult]:
        mk = lambda cleared: RunResult(run_index=i, cleared=cleared, acts_cleared=0,
                                       stellas=0, failed_at=None)
        return mk(a_cleared), mk(b_cleared)

    diverged = lambda a, b: a.cleared != b.cleared

    def _cmp(only_a: int, only_b: int) -> dict:
        n_agree = 489
        pairs = [_pair(i, True, True) for i in range(n_agree)]
        pairs += [_pair(n_agree + i, False, True) for i in range(only_b)]
        pairs += [_pair(n_agree + only_b + i, True, False) for i in range(only_a)]
        results_a = [a for a, _ in pairs]
        results_b = [b for _, b in pairs]
        return _paired_clear_summary("a", results_a, "b", results_b, diverged=diverged)

    cmp_unanimous = _cmp(only_a=0, only_b=11)
    cmp_split = _cmp(only_a=5, only_b=6)

    p_unanimous = cmp_unanimous["p_value"]
    p_split = cmp_split["p_value"]
    report_unanimous = format_paired_comparison(cmp_unanimous, "a", "b")
    report_split = format_paired_comparison(cmp_split, "a", "b")

    return (cmp_unanimous["n_diverged"] == 11 and cmp_split["n_diverged"] == 11
           and p_unanimous is not None and p_unanimous < SIGNIFICANCE_ALPHA
           and "not statistically significant" not in report_unanimous
           and p_split is not None and p_split >= SIGNIFICANCE_ALPHA
           and "not statistically significant" in report_split)


def main() -> None:
    roster = load_roster("data/roster.json")
    season = load_season("data/season.json")

    s_base = run_summary(roster, season, label="realistic")
    s_whale = run_summary(whale(roster), season, label="whale")
    s_scuffed = run_summary(scuffed(roster), season, label="scuffed")
    r_base, r_whale, r_scuffed = s_base["clear_rate"], s_whale["clear_rate"], s_scuffed["clear_rate"]

    n_acts = len(season.acts)
    print(f"whale roster:    {r_whale:.1%}   (want > 98%)   "
         f"avg acts cleared: {s_whale['avg_acts_cleared']:.2f}/{n_acts}")
    print(f"realistic:       {r_base:.1%}   (want somewhere between)   "
         f"avg acts cleared: {s_base['avg_acts_cleared']:.2f}/{n_acts}")
    print(f"scuffed roster:  {r_scuffed:.1%}   (want < 2%)   "
         f"avg acts cleared: {s_scuffed['avg_acts_cleared']:.2f}/{n_acts}")

    scout_cmp = scouting_advantage(roster, season)
    r_best_odds = scout_cmp["clear_rate_best_odds"]
    r_random_opp = scout_cmp["clear_rate_random"]
    scout_z = scout_cmp["z_score"]   # None if zero discordant outcome pairs -- see
                                     # simulate._paired_clear_summary's docstring
    scout_z_s = f"{scout_z:+.2f}" if scout_z is not None else "n/a (0 discordant pairs)"
    print(f"best-odds opp:   {r_best_odds:.1%}   (paired CRN comparison, n_diverged="
         f"{scout_cmp['n_diverged']}/{scout_cmp['n']}, z={scout_z_s})")
    print(f"random opp:      {r_random_opp:.1%}")

    ok = True
    if not r_whale > 0.98:
        print("FAIL: whale roster should be near-certain"); ok = False
    if not r_scuffed < 0.02:
        print("FAIL: scuffed roster should struggle"); ok = False
    if not (r_scuffed < r_base < r_whale):
        print("FAIL: ordering violated"); ok = False
    # a bare point-estimate comparison (r_best_odds >= r_random_opp) has
    # ~50% odds of "failing" purely from sampling noise even when the true
    # rates are equal, regardless of N (see scouting_advantage's docstring
    # above) -- test statistical significance instead, and only in the
    # direction that would mean scouting actually hurts. scout_z is None
    # when there are zero discordant outcome pairs to test at all -- that's
    # "no information," not "no effect," so it can't fail this check either
    # way (round 5: see simulate._paired_clear_summary's docstring).
    if scout_z is not None and scout_z < SCOUTING_Z_FAIL_THRESHOLD:
        print(f"FAIL: scouting the opponent pool should never hurt clear rate "
             f"(z={scout_z:.2f}, threshold={SCOUTING_Z_FAIL_THRESHOLD})"); ok = False

    if not lunar_charge_gate_ok():
        print("FAIL: Lunar-Charged gate should require a converter backed up by an enabler "
             "or a second converter -- a lone converter should not be enough"); ok = False
    if not wants_lunar_charged_gate_ok():
        print("FAIL: wants_lunar_charged should hard-penalize a team that isn't actually "
             "triggering Lunar-Charged, not just one lacking hydro+electro presence"); ok = False
    if not boon_purchase_resolves_at_purchase_time_ok():
        print("FAIL: buying the same reaction boon twice should advance the level by two, "
             "not silently no-op on a stale draw-time target level"); ok = False
    if not no_generic_boon_drawn_ok():
        print("FAIL: every boon should name a real season reaction pair, and the boon kind "
             "should stop being drawn once every reaction is maxed"); ok = False
    if not quick_score_synergy_boost_ok():
        print("FAIL: team-composition-locked supports should get a quick_score boost "
             "so they aren't pruned out of the candidate search"); ok = False
    if not parallel_determinism_ok(roster, season):
        print("FAIL: serial and parallel execution of the same batch (same base_seed) "
             "must agree exactly -- splitting by run_index is supposed to be an exact "
             "transformation under CRN, not an approximation"); ok = False
    if not paired_comparison_significance_ok():
        print("FAIL: a paired A/B's significance warning must be judged by the discordant-pair "
             "count and exact McNemar p-value, not n_diverged/n -- a unanimous 0-vs-11 split "
             "should read as decisive, and a 6-vs-5 split at the same n_diverged should still "
             "warn"); ok = False

    print("anchors OK" if ok else "anchors FAILED")


if __name__ == "__main__":
    main()