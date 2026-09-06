"""Sanity anchors. If these fail, the difficulty derivation or the logistic
steepness is broken -- fix the model, not the test.

Run: python test_anchors.py
"""

from __future__ import annotations

import copy
import random

from economy import apply_purchase, draw_event_slot
from models import (BoonOption, Character, EconomyState, EventSlot, Opponent,
                    SimConfig, load_roster, load_season)
from policies import GreedyTeamPolicy, RoleGapRecruitPolicy, _quick_score
from simulate import RunResult, _paired_clear_summary, compare_opponent_policies, simulate_many
from analytics import SIGNIFICANCE_ALPHA, format_paired_comparison, summarize
from engine import (ALL_HARD_GATE_TAGS, act_requirements, season_reaction_pairs,
                    team_scores)
from tools.character_model import load_characters
from ui import season_schema as sch

N = 300

# Task G (2026-09-06): the clear-rate anchors run against a FROZEN season and
# roster, never the live ones. Invariant 6 says the anchors are the spec -- but
# a spec has to hold something still. Once tools/build_roster.py can regenerate
# data/roster.json in one command and a season editor can rewrite
# data/season.json in another, an anchor bound to those files stops measuring
# the model at all: it measures whatever season the user is currently playing
# with whatever characters they currently own, and there is no longer any way
# to tell a real model regression from "this season is harder."
#
# The live files still get exercised -- see live_season_report() below, which
# is deliberately a REPORT and not an anchor, so it is free to move.
REFERENCE_SEASON = "data/reference_season.json"
REFERENCE_ROSTER = "data/reference_roster.json"
LIVE_SEASON = "data/season.json"
LIVE_ROSTER = "data/roster.json"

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
    season = load_season(REFERENCE_SEASON)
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


def hexerei_pair_gate_ok() -> bool:
    """Task G: Hexerei: Secret Rite fires only with 2+ Hexerei characters in the
    party (verified 2026-09-06 -- a per-character permanent unlock, but a
    team-composition gate at fight time). A lone Hexerei member must get
    nothing; a pair must get the bonus. Same synthetic-character shape as
    lunar_charge_gate_ok, for the same reason: the real roster's tags are
    hand-maintained and change between sessions, so a real-roster-dependent
    anchor would silently rot."""
    cfg = SimConfig()
    opp = Opponent(name="anchor-test", enemy_level=90, total_hp=3.0, tags=[])
    carry = _mk("AnchorCarry", "electro", "dps", tags=["on_field"], crit_value=2.0)
    hex1 = _mk("AnchorHex1", "hydro", "subdps", tags=["hexerei"])
    hex2 = _mk("AnchorHex2", "hydro", "subdps", tags=["hexerei"])
    plain1 = _mk("AnchorPlain1", "hydro", "subdps")
    plain2 = _mk("AnchorPlain2", "hydro", "subdps")
    healer = _mk("AnchorHealer", "geo", "healer")

    off_none, *_ = team_scores((carry, plain1, plain2, healer), opp, cfg)
    off_one, *_ = team_scores((carry, hex1, plain2, healer), opp, cfg)
    off_pair, *_ = team_scores((carry, hex1, hex2, healer), opp, cfg)

    # plain1/plain2/hex1/hex2 are identical apart from the tag, so a lone
    # Hexerei member must score EXACTLY the same as no Hexerei member at all.
    return off_one == off_none and off_pair > off_one


def calculator_deterministic_ok() -> bool:
    """Task G: tools/build_roster.py must be deterministic and idempotent --
    the same data/characters.json must produce byte-identical data/roster.json
    every time.

    This matters more than it looks. roster.json feeds a CRN-based simulator
    (Invariant 1), where two arms compared at the same run_index are supposed to
    see identical inputs. A calculator whose output wobbled -- unstable dict
    ordering, an unrounded float differing in its last bit between runs -- would
    desynchronise paired comparisons for a reason nobody would ever think to
    look for, and would show up as a mysterious few-point "effect" in a
    leave-one-out or policy A/B rather than as an obvious failure.

    Cheap: no simulation, so this costs the suite nothing."""
    from tools.build_roster import build, render
    renders = [render(build("data/characters.json", REFERENCE_SEASON,
                            verbose=False)[0])
               for _ in range(3)]
    return renders[0] == renders[1] == renders[2]


def roster_order_independent_ok(roster, season) -> bool:
    """Task G: the order characters appear in roster.json must not change any
    simulated result.

    tools/build_roster.py emits them name-sorted, which is a different order
    from the hand-written file it replaced, so this stopped being a free
    assumption the moment the roster became generated. It is also exactly the
    class of bug parallel_determinism_ok already caught once: team_scores's
    carry_element used to depend on team iteration order (fixed 2026-08-09).
    Verified here by running the same base_seed batch against a reversed roster
    and comparing every RunResult field."""
    cfg = SimConfig(n_runs=PARALLEL_CHECK_N)
    team_policy, recruit_policy = GreedyTeamPolicy(), RoleGapRecruitPolicy()
    a = simulate_many(roster, season, cfg, team_policy, recruit_policy,
                      n_traces=0, n_workers=1, progress_label="order(forward)")
    b = simulate_many(list(reversed(roster)), season, cfg, team_policy, recruit_policy,
                      n_traces=0, n_workers=1, progress_label="order(reversed)")
    fields = ["cleared", "acts_cleared", "stellas", "failed_at", "restarts_used",
              "arcanas_cleared", "final_flowers", "opponent_choices"]
    return all(getattr(x, f) == getattr(y, f)
               for x, y in zip(a.results, b.results) for f in fields)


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


# ---------------------------------------------------------------------------
# Task H (2026-09-06): season editor.
#
# All three are cheap (no simulation) and all three guard the same failure
# mode -- the editor quietly telling the user something the simulator does not
# actually do. That is worse than a crash here, because the user calibrates
# against these numbers by hand and would have no way to notice.
# ---------------------------------------------------------------------------

# A small battery of synthetic teams, spread so that between them they can
# trigger every matchup rule in team_scores: elements present or absent, ranged
# or not, healer or not, Lunar-Charged active or not.
def _tag_probe_teams() -> list[tuple[Character, ...]]:
    return [
        (_mk("PrHydroDps", "hydro", "dps", tags=["on_field"], crit_value=2.0),
         _mk("PrCryoSub", "cryo", "subdps"),
         _mk("PrElecSub", "electro", "subdps"),
         _mk("PrHealer", "dendro", "healer")),
        (_mk("PrPyroDps", "pyro", "dps", tags=["on_field"], crit_value=2.0),
         _mk("PrElecSub2", "electro", "subdps"),
         _mk("PrShield", "geo", "shielder"),
         _mk("PrAnemo", "anemo", "support")),
        (_mk("PrCryoRanged", "cryo", "dps", tags=["on_field", "ranged"], crit_value=2.0),
         _mk("PrHydroHeal", "hydro", "healer"),
         _mk("PrHydroRanged", "hydro", "subdps", tags=["ranged"]),
         _mk("PrElecSub3", "electro", "subdps")),
        (_mk("PrConverter", "electro", "dps", tags=["on_field", "lunar_charge"], crit_value=2.0),
         _mk("PrEnabler", "hydro", "subdps", tags=["lunar_charge_enabler"]),
         _mk("PrCryoSub2", "cryo", "subdps"),
         _mk("PrSelfHeal", "pyro", "subdps", tags=["self_heal"])),
    ]


def _tag_changes_anything(tag: str) -> bool:
    """Does adding this one tag to an opponent change ANY number the simulator
    computes -- either the derived requirements or any probe team's scores?"""
    cfg = SimConfig()
    teams = _tag_probe_teams()
    for objective in ("dps", "survival"):
        base = Opponent(name="probe", enemy_level=92, total_hp=4.0, enemy_count=3,
                        objective=objective, tags=[])
        tagged = Opponent(name="probe", enemy_level=92, total_hp=4.0, enemy_count=3,
                          objective=objective, tags=[tag])
        if act_requirements(base, cfg) != act_requirements(tagged, cfg):
            return True
        for team in teams:
            if team_scores(team, base, cfg) != team_scores(team, tagged, cfg):
                return True
    return False


def season_editor_tag_catalogue_ok() -> bool:
    """The editor's opponent-tag catalogue must describe what engine.py actually
    does, in both directions.

    Every tag the editor offers as LIVE has to move a real number, or the user
    is calibrating a boss with a control that does nothing. Every tag it labels
    "recorded but not modelled" has to genuinely move nothing, or the UI is
    telling the user to ignore a knob that is quietly changing their clear rate.
    And every hard gate the engine knows about must appear in the catalogue, so
    adding one to engine.py without teaching the editor about it fails here
    rather than silently going missing from the UI."""
    for tag, info in sch.OPPONENT_TAGS.items():
        live = _tag_changes_anything(tag)
        if info["kind"] == "inert" and live:
            return False
        if info["kind"] != "inert" and not live:
            return False

    catalogued_hard = {t for t, i in sch.OPPONENT_TAGS.items() if i["kind"] == "hard"}
    if catalogued_hard != set(ALL_HARD_GATE_TAGS):
        return False

    # Every tag a reaction row names must exist in the catalogue and be
    # classified consistently with which half of the row it is...
    row_tags = set()
    for row in sch.REACTION_ROWS:
        if row["soft"]:
            if sch.OPPONENT_TAGS.get(row["soft"], {}).get("kind") != "soft":
                return False
            row_tags.add(row["soft"])
        if row["hard"]:
            if sch.OPPONENT_TAGS.get(row["hard"], {}).get("kind") != "hard":
                return False
            row_tags.add(row["hard"])

    # ...and the other way round: the UI renders soft/hard tags ONLY through the
    # reaction control, never as a plain chip, so a soft or hard tag with no
    # reaction row would be unreachable in the editor -- present in the file
    # format and impossible to set.
    return {t for t, i in sch.OPPONENT_TAGS.items()
            if i["kind"] in ("soft", "hard")} == row_tags


def season_editor_derive_matches_engine_ok() -> bool:
    """The difficulty the editor SHOWS must be the difficulty the simulator
    USES -- bit for bit.

    This is the single most likely thing in the editor to drift: it would be
    very easy for someone to inline the DEF formula into the UI for speed, and
    the result would look right while the user calibrated enemy_level and
    total_hp against a number no simulation ever consumes. Checked against every
    opponent and arcana challenge in both seasons, plus synthetic corners that
    exercise each branch of act_requirements (grouped, heavy_pressure, the
    survival objective multiplier) -- and again through the dict-of-strings path
    the browser actually posts."""
    cfg = SimConfig()
    opponents = []
    for path in (REFERENCE_SEASON, LIVE_SEASON):
        season = load_season(path)
        for act in season.acts:
            opponents.extend(act.opponents)
        for arc in season.arcana:
            opponents.append(Opponent(name=arc.name, enemy_level=arc.enemy_level,
                                      total_hp=arc.total_hp, enemy_count=arc.enemy_count,
                                      objective=arc.objective, tags=list(arc.tags)))
    for level in (1, 85, 90, 100, 110):
        for count in (1, 2, 7):
            for tags in ([], ["grouped"], ["heavy_pressure"], ["grouped", "heavy_pressure"]):
                for objective in ("dps", "survival"):
                    opponents.append(Opponent(name="synthetic", enemy_level=level,
                                              total_hp=3.5, enemy_count=count,
                                              objective=objective, tags=list(tags)))

    for opp in opponents:
        want = act_requirements(opp, cfg)
        got = sch.derive_requirements(opp, cfg)
        if (got["offense_req"], got["survival_req"]) != want:
            return False
        as_form = {"name": opp.name, "enemy_level": str(opp.enemy_level),
                   "total_hp": str(opp.total_hp), "enemy_count": str(opp.enemy_count),
                   "objective": opp.objective, "tags": list(opp.tags),
                   "weight": str(opp.weight)}
        got2 = sch.derive_requirements(as_form, cfg)
        if (got2["offense_req"], got2["survival_req"]) != want:
            return False
    return True


def season_editor_roundtrip_ok() -> bool:
    """Opening a season in the editor and saving it unchanged must not change
    what the simulator loads.

    Field ordering and default-valued keys are allowed to differ (the writer
    drops defaults, exactly as tools/build_roster.py does for roster.json);
    every value the loader ends up with must not. Also checks that the old flat
    single-enemy act form survives the trip, since models._parse_act accepts it
    and this editor must not be the thing that breaks it."""
    import json
    import shutil
    import tempfile
    from pathlib import Path

    tmpdir = Path(tempfile.mkdtemp())
    backups = tmpdir / "backups"
    try:
        for path in (REFERENCE_SEASON, LIVE_SEASON):
            # Go through the real save path (back up -> temp file -> os.replace),
            # not a bare write_text: the write is half of what has to round-trip.
            out = tmpdir / "roundtrip.json"
            original = Path(path).read_bytes()
            out.write_bytes(original)
            doc, _notes = sch.load_editable(out)
            written = sch.save(doc, out, backups)
            if load_season(path) != load_season(out):
                return False
            # BYTE comparison, deliberately. Comparing decoded text hid a real
            # bug: the backup was written through Windows text mode, so every
            # "\n" came back as "\r\n" and the "copy" was a line longer per
            # line than the original. read_text() translated it right back and
            # the check passed anyway.
            if not written["backup"] or Path(written["backup"]).read_bytes() != original:
                return False

        # Old flat single-enemy act form -> pool form. Semantically identical is
        # the bar, not byte-identical: the editor normalises the shape, and says
        # so in the UI rather than doing it silently.
        flat = {
            "name": "flat-form season", "elements": ["hydro", "electro", "cryo"],
            "opening_characters": ["A", "B", "C", "D", "E", "F"],
            "special_guests": [],
            "acts": [{"index": 1, "name": "Flat act", "enemy_level": 88,
                      "total_hp": 2.5, "enemy_count": 3, "objective": "dps",
                      "tags": ["grouped"]}],
            "arcana": [],
        }
        src = tmpdir / "flat.json"
        src.write_text(json.dumps(flat), encoding="utf-8")
        doc, notes = sch.load_editable(src)
        if not notes:
            return False           # the conversion must be reported, not silent
        dst = tmpdir / "flat_out.json"
        dst.write_text(sch.to_json_text(doc), encoding="utf-8")
        return load_season(src) == load_season(dst)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Task I (2026-09-06): character editor.
#
# All four are cheap (no simulation). Three guard the same failure mode the
# season editor's anchors guard -- the editor telling the user something the
# rest of the codebase does not do -- and the fourth guards the one thing that
# is genuinely destructive if it goes wrong: a re-import silently overwriting
# hand-entered judgement calls that nothing can re-derive.
# ---------------------------------------------------------------------------

def _sandbox_data(tmpdir, season=LIVE_SEASON):
    """Copies of the three real data files in a scratch directory, so an editor
    anchor can exercise the real save path -- backups, atomic writes, the
    calculator regenerating roster.json -- without ever writing into data/."""
    import shutil
    from pathlib import Path
    paths = {}
    for key, src in (("characters", "data/characters.json"),
                     ("roster", LIVE_ROSTER), ("season", season)):
        dst = Path(tmpdir) / f"{key}.json"
        shutil.copy(src, dst)
        paths[key] = dst
    return paths


def character_editor_roundtrip_ok() -> bool:
    """Opening characters.json in the editor and saving it unchanged must
    change nothing the rest of the pipeline can see.

    Three separate bars, and they are deliberately different:

      - characters.json must come back BYTE-identical. It is hand-maintained
        and hand-read, so a save that reformatted 35 characters -- or dropped
        the six "_comment" keys that record why a kit_quality is what it is --
        would destroy exactly the reasoning nothing can re-derive. (That was a
        real bug: OwnedCharacter.from_json used to strip "_"-prefixed keys and
        never emit them again.)

      - roster.json must come back byte-identical to what tools/build_roster.py
        produces from the same input, because the editor must never write that
        file itself. This is the mechanical half of the generated-file rule.

      - both backups must match the pre-save bytes, compared AS BYTES. The
        season editor's first version compared decoded text, which hid a real
        CRLF-doubling bug because read_text() translated it straight back.
    """
    import shutil
    import tempfile
    from pathlib import Path

    from tools.build_roster import build, render
    from ui import character_schema as chsch

    tmpdir = Path(tempfile.mkdtemp())
    try:
        for season in (LIVE_SEASON, REFERENCE_SEASON):
            paths = _sandbox_data(tmpdir, season)
            before_chars = paths["characters"].read_bytes()
            doc, _notes = chsch.load_editable(paths["characters"])
            if len(doc["characters"]) != len(load_characters(paths["characters"])):
                return False
            before_roster = paths["roster"].read_bytes()

            res = chsch.save(doc, paths["characters"], paths["roster"], paths["season"])

            if paths["characters"].read_bytes() != before_chars:
                return False
            expected = render(build(str(paths["characters"]), str(paths["season"]),
                                    verbose=False)[0])
            if paths["roster"].read_text(encoding="utf-8") != expected:
                return False
            for key, before in (("characters", before_chars), ("roster", before_roster)):
                backup = res[key]["backup"]
                if not backup or Path(backup).read_bytes() != before:
                    return False
            # Every "_comment" in the source file has to still be there.
            import json
            src = json.loads(before_chars.decode("utf-8"))
            out = json.loads(paths["characters"].read_text(encoding="utf-8"))
            src_notes = {c["name"]: c["_comment"] for c in src["characters"] if "_comment" in c}
            out_notes = {c["name"]: c.get("_comment") for c in out["characters"]
                         if c["name"] in src_notes}
            if src_notes != out_notes:
                return False
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def character_editor_derive_matches_engine_ok() -> bool:
    """The strength decomposition the editor SHOWS must multiply out to
    engine.char_offense / char_sustain exactly.

    Same rule as season_editor_derive_matches_engine_ok, on the other file. The
    editor exists to let the user calibrate kit_quality, archetype and
    preferred_sets against the numbers the simulator actually uses; a second,
    slightly-different copy of char_offense in the UI would have them tuning
    against a number nothing consumes, while looking entirely correct.

    Checked over every real character in both seasons, plus synthetic corners
    for the branches a real roster may not currently contain: a failed ER
    breakpoint (the flat ER_FAIL_OFFENSE_MULT), a 4-star C6 (the other
    constellation table), a healer (crit_value present but not read for that
    role), and a character with no artifacts at all (the `unconverted`
    passthrough).
    """
    from ui import character_schema as chsch

    def check(entry, season) -> bool:
        d = chsch.derive_character(entry, season)
        off, sus = d["offense"], d["sustain"]
        return (d["matches_engine"]
                and abs(off["total"] - off["engine"]) < 1e-9
                and abs(sus["total"] - sus["engine"]) < 1e-9)

    doc, _ = chsch.load_editable("data/characters.json")
    for season_path in (LIVE_SEASON, REFERENCE_SEASON):
        season = load_season(season_path)
        for entry in doc["characters"]:
            if not check(entry, season):
                return False

    season = load_season(REFERENCE_SEASON)
    base = dict(doc["characters"][0])
    corners = [
        {**base, "name": "AnchorErFail", "role": "dps", "archetype": "crit_dps",
         "artifacts": None, "unconverted": {"build_rv": 1.0, "main_stat_weight": 1.0,
                                            "set_quality": 1.0, "crit_value": 2.0,
                                            "er_ok": False}},
        {**base, "name": "Anchor4C6", "rarity": 4, "constellation": 6, "role": "subdps",
         "artifacts": None, "unconverted": {"build_rv": 0.8, "er_ok": True}},
        {**base, "name": "Anchor5C6", "rarity": 5, "constellation": 6, "role": "dps",
         "archetype": "crit_dps", "artifacts": None,
         "unconverted": {"build_rv": 0.8, "crit_value": 2.4, "er_ok": True}},
        {**base, "name": "AnchorHealer", "role": "healer", "archetype": "hp_scaler",
         "artifacts": None, "unconverted": {"build_rv": 0.9, "crit_value": 1.8,
                                            "er_ok": True}},
        {**base, "name": "AnchorShielder", "role": "shielder", "level": 60,
         "kit_quality": 0.55, "artifacts": None, "unconverted": {"build_rv": 0.3}},
    ]
    return all(check(c, season) for c in corners)


def calculator_declines_rather_than_defaults_ok() -> bool:
    """A derivation whose inputs are missing must DECLINE, and a declined field
    must be visibly a fallback -- never a number that looks measured.

    Added 2026-09-06 (Task G2). Two fields can decline, and each had a specific
    way of being silently wrong that this pins:

      er_ok        The artifact-only ER total is a FLOOR, because every missing
                   term (weapon substat, kit passive) only adds. So a floor
                   already over the requirement PROVES True and must derive; a
                   floor under it proves nothing and must decline. Deriving
                   `False` from the floor is the mistake that produced 17
                   confident, wrong Falses in the first round trip, and
                   engine.py turns a wrong False straight into a flat
                   ER_FAIL_OFFENSE_MULT.
      set_quality  Empty preferred_sets used to score the off-set floor, which
                   conflated "wears no set" (a real measurement) with "we were
                   never told which set is right" (a penalty for an unfilled
                   config field). The first must derive, the second must
                   decline -- the same rule er_ok follows, which is the point:
                   the two were inconsistent before this.

    Also pins that the fallback is the `unconverted` HAND value when one exists
    and is labelled "assumed" when one does not, because those two must never
    read the same in the report or the editor.
    """
    from tools.build_roster import _build_character
    from tools.character_model import OwnedCharacter
    from tools.strength import SET_QUALITY_OFF, compute_set_quality, derive

    season = load_season(REFERENCE_SEASON)
    piece = {"slot": "flower", "set": "GoldenTroupe", "level": 20, "rarity": 5,
             "main": "hp", "substats": {"enerRech_": 6.5}}

    def mk(**over) -> OwnedCharacter:
        base = {"name": "AnchorDecline", "element": "electro", "rarity": 5,
                "role": "subdps", "archetype": "crit_dps", "er_requirement": 1.2,
                "nonartifact_er": 1.0, "preferred_sets": [],
                "artifacts": [dict(piece)],
                "unconverted": {"er_ok": False, "set_quality": 0.85}}
        base.update(over)
        return OwnedCharacter.from_json(base)

    def prov(c) -> dict:
        out: dict = {}
        _build_character(c, season, False, provenance=out)
        return out

    # -- er_ok ---------------------------------------------------------------
    # Floor UNDER the requirement (one 6.5% ER substat -> ~106% vs 120%):
    # undecidable, so decline and carry the hand value (False).
    low = mk()
    if derive(low).er_derivable or prov(low)["er_ok"] != "hand":
        return False
    if _build_character(low, season, False).er_ok is not False:
        return False

    # Floor OVER the requirement: proven True regardless of the missing weapon.
    high = mk(artifacts=[dict(piece, slot=sl, substats={"enerRech_": 25.0})
                         for sl in ("flower", "plume")])
    if not derive(high).er_derivable or prov(high)["er_ok"] != "derived":
        return False
    if _build_character(high, season, False).er_ok is not True:
        return False

    # nonartifact_er supplied: derives in BOTH directions, including False.
    supplied = mk(nonartifact_er=1.0001)
    if not derive(supplied).er_derivable:
        return False
    if _build_character(supplied, season, False).er_ok is not False:
        return False

    # No hand value at all -> "assumed", not "hand", and permissive.
    orphan = mk(unconverted=None)
    if prov(orphan)["er_ok"] != "assumed":
        return False
    if _build_character(orphan, season, False).er_ok is not True:
        return False

    # -- set_quality ---------------------------------------------------------
    # Nothing reaches 2 pieces of any set: no preference could beat the floor,
    # so this is a real measurement and must DERIVE.
    off_set = mk(artifacts=[dict(piece, slot=sl, set=f"Set{i}") for i, sl
                            in enumerate(("flower", "plume", "sands"))])
    q, derivable, ceiling = compute_set_quality(off_set)
    if not derivable or q != SET_QUALITY_OFF or ceiling is not None:
        return False
    if prov(off_set)["set_quality"] != "derived":
        return False
    if _build_character(off_set, season, False).set_quality != SET_QUALITY_OFF:
        return False

    # A clean 4pc with no preference stated: the floor would be a penalty for an
    # unfilled field, so DECLINE and carry the hand value (0.85, not 0.7).
    four = [dict(piece, slot=sl) for sl in ("flower", "plume", "sands", "goblet")]
    unknown = mk(artifacts=four)
    q, derivable, ceiling = compute_set_quality(unknown)
    if derivable or ceiling != 1.0:
        return False
    if prov(unknown)["set_quality"] != "hand":
        return False
    if _build_character(unknown, season, False).set_quality != 0.85:
        return False

    # Same pieces, preference now stated: derives, and beats the fallback.
    named = mk(artifacts=four, preferred_sets=["GoldenTroupe"])
    q, derivable, ceiling = compute_set_quality(named)
    if not derivable or q != 1.0 or prov(named)["set_quality"] != "derived":
        return False

    # -- the editor must SAY so ----------------------------------------------
    from ui import character_schema as chsch
    for c, field in ((low, "er_ok"), (unknown, "set_quality")):
        d = chsch.derive_character(c.to_json(), season)
        if d["provenance"].get(field) != "hand":
            return False
        if not any("NOT DERIVED" in f["text"] for f in d["flags"]):
            return False
    return True


def talent_avg_override_has_an_exit_path_ok() -> bool:
    """Entering real talent levels while talent_avg_override is set must WARN.

    The override exists only to reproduce the fractional talent_avg values the
    hand-written roster.json held (9.5, 6.7), which no triple of integers
    reproduces -- and it wins over `talents`. Without this warning it silently
    outlives its migration: a user who later fills in real levels sees them have
    no effect, with nothing anywhere saying why.
    """
    from tools.character_model import OwnedCharacter
    from tools.validate_characters import validate

    season = load_season(REFERENCE_SEASON)
    base = {"name": "AnchorOverride", "element": "electro", "rarity": 5,
            "role": "subdps", "archetype": "crit_dps", "artifacts": None,
            "unconverted": {"build_rv": 0.8, "er_ok": True}}

    def warns(entry) -> bool:
        report = validate([OwnedCharacter.from_json(entry)], season)
        return any("talent_avg_override" in w and "IGNORED" in w
                   for w in report.warnings)

    # Override + the 0/0/0 migration sentinel: the legitimate migration state,
    # must stay quiet, or the warning is noise on every character that has one.
    if warns({**base, "talent_avg_override": 9.5,
              "talents": {"auto": 0, "skill": 0, "burst": 0}}):
        return False
    # Override + real levels: the override is silently winning. Must warn.
    if not warns({**base, "talent_avg_override": 9.5,
                  "talents": {"auto": 10, "skill": 9, "burst": 9}}):
        return False
    # Override cleared: quiet again, and the real levels are now what
    # talent_avg reports -- i.e. the exit actually leads somewhere.
    cleared = {**base, "talent_avg_override": None,
               "talents": {"auto": 10, "skill": 9, "burst": 9}}
    c = OwnedCharacter.from_json(cleared)
    if warns(cleared) or abs(c.talent_avg - 28 / 3) > 1e-9:
        return False
    # And the editor surfaces it as something to clear, not as a normal field.
    from ui import character_schema as chsch
    d = chsch.derive_character({**base, "talent_avg_override": 9.5,
                                "talents": {"auto": 10, "skill": 9, "burst": 9}},
                               season)
    return any("talent_avg_override" in f["text"] and "clear it" in f["text"]
               for f in d["flags"])


def character_editor_tag_catalogue_ok() -> bool:
    """The editor's character-tag catalogue must agree with the authoritative
    live/inert split in tools/validate_characters.py, in both directions.

    An editor that offered an unmodelled tag beside the live ones with no
    visual difference would quietly invite the user to tune a knob that is not
    connected to anything -- the same reason the season editor classifies
    opponent tags rather than listing them. Kept as an anchor because the two
    tables live in different files and a new tag will be added to one of them
    first.
    """
    from tools.validate_characters import INERT_TAGS, KNOWN_TAGS, LIVE_TAGS
    from ui.character_schema import CHARACTER_TAGS

    if set(CHARACTER_TAGS) != set(KNOWN_TAGS):
        return False
    for tag, info in CHARACTER_TAGS.items():
        kind = info["kind"]
        if kind == "inert" and tag not in INERT_TAGS:
            return False
        if kind in ("live", "derived") and tag not in LIVE_TAGS:
            return False
        if not info.get("desc") or not info.get("label"):
            return False
    # "hexerei" is the one tag the calculator emits rather than the user
    # setting it; if that ever stops being true the catalogue is lying.
    return CHARACTER_TAGS["hexerei"]["kind"] == "derived"


def character_editor_import_merge_ok() -> bool:
    """A Genshin Optimizer re-import must update artifacts without disturbing
    anything hand-entered, must not duplicate characters, and must be
    idempotent.

    This is the destructive-failure anchor of the set. GO knows about artifacts;
    it does not know about kit_quality, archetype, role, tags, buff_elements,
    kit unlocks, ownership flags, or weapon_quality -- and its character block
    is bulk-defaulted (level 90 / C0 / 9-9-9 / starter weapons for this
    account), so importing it wholesale would flatten real hand-entered
    investment. The merge therefore defaults to artifacts only and offers the
    rest per character; both halves are checked here.
    """
    from ui import character_schema as chsch

    doc, _ = chsch.load_editable("data/characters.json")
    target = doc["characters"][0]
    key = target["go_key"]
    export = {
        "format": "GOOD", "version": 3, "source": "anchor",
        "characters": [{"key": key, "level": 70, "constellation": 3,
                        "talent": {"auto": 9, "skill": 9, "burst": 9}}],
        "weapons": [{"key": "AnchorBlade", "level": 90, "refinement": 5,
                     "location": key}],
        "artifacts": [{"setKey": "AnchorSet", "slotKey": "flower", "level": 20,
                       "rarity": 5, "mainStatKey": "hp", "location": key,
                       "substats": [{"key": "critRate_", "value": 7.8},
                                    {"key": "", "value": 0}]}],
    }

    plan = chsch.plan_import(doc, export)
    if plan["default_groups"] != ["artifacts"]:
        return False
    if [r["name"] for r in plan["rows"]] != [target["name"]]:
        return False

    # 1. Default import: artifacts move, nothing else does.
    merged, log = chsch.apply_import(doc, export, {target["name"]: plan["default_groups"]})
    if len(merged["characters"]) != len(doc["characters"]):
        return False                      # updated in place, never duplicated
    after = next(c for c in merged["characters"] if c["name"] == target["name"])
    if after["artifacts"] == target["artifacts"] or len(after["artifacts"]) != 1:
        return False
    user_owned = ("kit_quality", "archetype", "archetype_reviewed", "role", "element",
                  "rarity", "preferred_sets", "er_requirement", "nonartifact_crit",
                  "nonartifact_er", "kit_unlocks", "tags", "buff_elements", "owned",
                  "is_trial", "is_support_cast", "unconverted",
                  "level", "constellation", "talents", "weapon")
    if any(after[f] != target[f] for f in user_owned):
        return False
    if not log:
        return False

    # 2. Idempotent: re-planning against the already-merged document finds
    #    nothing left to do for the artifact group.
    replan = chsch.plan_import(merged, export)
    if any(ch["group"] == "artifacts"
           for row in replan["rows"] if row["name"] == target["name"]
           for ch in row["changes"]):
        return False

    # 3. Opting in to every group updates the suspect fields -- but
    #    weapon_quality is hand-calibrated and must survive even then.
    full, _ = chsch.apply_import(doc, export, {target["name"]: plan["groups"]})
    got = next(c for c in full["characters"] if c["name"] == target["name"])
    if got["level"] != 70 or got["constellation"] != 3:
        return False
    if got["talents"] != {"auto": 9, "skill": 9, "burst": 9}:
        return False
    if got["talent_avg_override"] is not None:
        return False                      # real levels must supersede the override
    if got["weapon"]["name"] != "AnchorBlade" or got["weapon"]["refinement"] != 5:
        return False
    if got["weapon"]["quality"] != target["weapon"]["quality"]:
        return False
    if any(got[f] != target[f] for f in ("kit_quality", "archetype", "tags",
                                         "buff_elements", "unconverted")):
        return False

    # 4. A character absent from the export keeps everything, and one present
    #    in the export but not in characters.json is reported, never created.
    others = [c for c in merged["characters"] if c["name"] != target["name"]]
    if any(c != next(o for o in doc["characters"] if o["name"] == c["name"])
           for c in others):
        return False
    export["characters"].append({"key": "SomeoneNotOwned", "level": 90})
    return chsch.plan_import(doc, export)["in_export_only"] == ["SomeoneNotOwned"]


def live_season_report() -> str:
    """NOT AN ANCHOR. Runs the live roster against the live season and reports
    the clear rate, with nothing asserted about it -- it is free to move, and
    moving is the normal case (a new season is a new difficulty curve; a
    regenerated roster is a different account).

    This exists because pinning the anchors to a frozen reference (see
    REFERENCE_SEASON above) took away the one number the user actually wants
    from this script: "how is my roster doing THIS season". Deliberately run at
    the same N and the same policy stack as the realistic anchor so the two
    print side by side and are directly comparable -- main.py is not a
    substitute, since it defaults to ThresholdTeamPolicy(0.85) where the
    anchors use GreedyTeamPolicy, so its number answers a different question."""
    roster = load_roster(LIVE_ROSTER)
    season = load_season(LIVE_SEASON)
    s = run_summary(roster, season, label="live season")
    return (f"live season:     {s['clear_rate']:.1%}   (report, NOT an anchor -- free to move)   "
            f"avg acts cleared: {s['avg_acts_cleared']:.2f}/{len(season.acts)}\n"
            f"                 season={season.name}\n"
            f"                 roster={len(roster)} characters, N={N}")


def main(skip_live: bool = False) -> None:
    roster = load_roster(REFERENCE_ROSTER)
    season = load_season(REFERENCE_SEASON)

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
    if not hexerei_pair_gate_ok():
        print("FAIL: Hexerei: Secret Rite should need 2+ Hexerei members on the team -- "
             "a lone member must score exactly the same as none"); ok = False
    if not calculator_deterministic_ok():
        print("FAIL: tools/build_roster.py must produce byte-identical output from the "
             "same characters.json -- roster.json feeds a CRN-based simulator, and a "
             "wobbling input desynchronises every paired comparison"); ok = False
    if not roster_order_independent_ok(roster, season):
        print("FAIL: the order of characters in roster.json must not change any result "
             "-- build_roster emits them name-sorted, which is not the order the "
             "hand-written file used"); ok = False
    if not parallel_determinism_ok(roster, season):
        print("FAIL: serial and parallel execution of the same batch (same base_seed) "
             "must agree exactly -- splitting by run_index is supposed to be an exact "
             "transformation under CRN, not an approximation"); ok = False
    if not season_editor_tag_catalogue_ok():
        print("FAIL: the season editor's tag catalogue must match engine.py -- every tag "
             "it offers as live has to move a real number, every tag it calls 'not "
             "modelled' has to move none, and every engine hard gate must appear"); ok = False
    if not season_editor_derive_matches_engine_ok():
        print("FAIL: the difficulty the season editor SHOWS must equal "
             "engine.act_requirements exactly -- otherwise the user hand-calibrates "
             "enemy_level/total_hp against a number no simulation consumes"); ok = False
    if not season_editor_roundtrip_ok():
        print("FAIL: opening a season in the editor and saving it unchanged must leave "
             "what load_season reads semantically identical, and must back the old file "
             "up first"); ok = False
    if not character_editor_roundtrip_ok():
        print("FAIL: opening characters.json in the editor and saving it unchanged must "
             "leave that file byte-identical (hand comments included), must regenerate "
             "roster.json to exactly what tools/build_roster.py produces, and must back "
             "both up first"); ok = False
    if not character_editor_derive_matches_engine_ok():
        print("FAIL: the strength decomposition the character editor SHOWS must multiply "
             "out to engine.char_offense/char_sustain -- otherwise the user calibrates "
             "kit_quality and archetype against a number no simulation consumes"); ok = False
    if not character_editor_tag_catalogue_ok():
        print("FAIL: the character editor's tag catalogue must match "
             "tools/validate_characters.py in both directions -- a tag it shows as live "
             "must be read by something, and one it calls 'not modelled' must not be"); ok = False
    if not character_editor_import_merge_ok():
        print("FAIL: a Genshin Optimizer re-import must update artifacts in place without "
             "duplicating characters or touching hand-entered fields (kit_quality, "
             "archetype, tags, weapon_quality, ownership flags)"); ok = False
    if not calculator_declines_rather_than_defaults_ok():
        print("FAIL: a derivation whose inputs are missing must decline, not default -- an "
             "ER floor over the requirement must still PROVE er_ok, an empty preferred_sets "
             "must decline rather than score the off-set floor, and every declined field "
             "must reach the report and the editor labelled as a fallback"); ok = False
    if not talent_avg_override_has_an_exit_path_ok():
        print("FAIL: talent_avg_override must warn once real talent levels are entered -- it "
             "wins over them, so without the warning it silently outlives its migration"); ok = False
    if not paired_comparison_significance_ok():
        print("FAIL: a paired A/B's significance warning must be judged by the discordant-pair "
             "count and exact McNemar p-value, not n_diverged/n -- a unanimous 0-vs-11 split "
             "should read as decisive, and a 6-vs-5 split at the same n_diverged should still "
             "warn"); ok = False

    print("anchors OK" if ok else "anchors FAILED")

    if not skip_live:
        print()
        print("--- live-season report (informational; not part of the pass/fail above) ---")
        print(f"reference:       {r_base:.1%}   (the spec -- frozen season+roster, "
             f"{REFERENCE_SEASON.split('/')[-1]})")
        print(live_season_report())


if __name__ == "__main__":
    import sys
    main(skip_live="--skip-live" in sys.argv)