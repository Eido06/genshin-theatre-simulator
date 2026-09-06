"""Artifact archetypes: what "a good build" means for a given character.

Every number in this module is an ESTIMATE, in the same spirit as
data/season.json's hand-calibrated enemy stats -- but unlike a hand-assigned
build_rv, these are *reproducible*: a future session can read the weights and
see exactly why a character scored what they scored.

Why an explicit per-character `archetype` field rather than deriving it from
`role`: role is about what a character does for the TEAM (engine.py's
ROLE_OFFENSE_WEIGHT / ROLE_SUSTAIN_WEIGHT), archetype is about what their
ARTIFACTS should say. Those genuinely come apart -- Furina is a `subdps` built
as an `hp_scaler`, Kuki Shinobu is a `healer` built as an `em_driver`, Xingqiu
is a `subdps` built as an `atk_support`. Guessing one from the other would be
wrong for a meaningful slice of any real roster.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Game constants (these are the real numbers, not estimates)
# ---------------------------------------------------------------------------

# Maximum value of a single 5-star substat roll. Roll value ("RV") for one
# substat is value / max_roll, so a stat sitting at exactly one max roll
# contributes 1.0.
MAX_SUBSTAT_ROLL_5STAR: dict[str, float] = {
    "hp": 298.75, "atk": 19.45, "def": 23.15,
    "hp_": 5.83, "atk_": 5.83, "def_": 7.29,
    "eleMas": 23.31, "enerRech_": 6.48,
    "critRate_": 3.89, "critDMG_": 7.77,
}

# Value of each main stat on a fully levelled (+20) 5-star piece.
MAIN_STAT_MAX_5STAR: dict[str, float] = {
    "hp": 4780.0, "atk": 311.0,
    "hp_": 46.6, "atk_": 46.6, "def_": 58.3,
    "eleMas": 186.5, "enerRech_": 51.8,
    "critRate_": 31.1, "critDMG_": 62.2,
    "heal_": 35.9, "physical_dmg_": 58.3,
    "pyro_dmg_": 46.6, "hydro_dmg_": 46.6, "electro_dmg_": 46.6,
    "cryo_dmg_": 46.6, "anemo_dmg_": 46.6, "geo_dmg_": 46.6,
    "dendro_dmg_": 46.6,
}

# A 5-star main stat starts at ~15% of its +20 value and climbs to it. The real
# curve is very slightly convex; linear interpolation is inside Invariant 7's
# stated ~15% tolerance, and in practice barely matters here -- 236 of the 434
# artifacts in the current export are already at +20.
MAIN_STAT_BASE_FRACTION = 0.15
MAX_ARTIFACT_LEVEL = 20

SLOTS = ("flower", "plume", "sands", "goblet", "circlet")
# flower/plume mains are fixed (flat HP / flat ATK), so they carry no
# information about whether the build is well-chosen -- main_stat_weight
# averages over these three only.
CHOOSABLE_SLOTS = ("sands", "goblet", "circlet")

ELEMENTAL_GOBLETS = {f"{e}_dmg_" for e in
                     ("pyro", "hydro", "electro", "cryo", "anemo", "geo", "dendro")}


def main_stat_value(main_key: str, level: int, rarity: int = 5) -> float:
    """Value of `main_key` on a piece at `level`. 4-star pieces are scaled down
    by a flat factor -- the current export is 100% 5-star, so this branch is
    untested against real data and deliberately crude."""
    top = MAIN_STAT_MAX_5STAR.get(main_key, 0.0)
    if rarity < 5:
        top *= 0.80
    frac = MAIN_STAT_BASE_FRACTION + (1.0 - MAIN_STAT_BASE_FRACTION) * (
        min(level, MAX_ARTIFACT_LEVEL) / MAX_ARTIFACT_LEVEL)
    return top * frac


# ---------------------------------------------------------------------------
# Archetypes (ESTIMATE)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Archetype:
    """`substat_weights` scores roll value: 1.0 = this stat is the point of the
    build, 0.0 = a dead roll. Crit is present here for archetypes that do NOT
    get a separate `crit_value` (engine.py only reads crit_value for dps/subdps);
    strength.py zeroes the crit weights whenever crit_value is being computed,
    so crit is never counted in both places. See CRIT_SUBSTATS in strength.py.

    The benchmark is the weighted roll total that should score build_rv = 1.0,
    and there are TWO of them because the crit-exclusion rule changes the scale
    by roughly half. Measured on this account's 22 real builds: median weighted
    rolls were 6.8 with crit excluded and 13.1 with crit included. Using one
    benchmark for both paths was a real bug found by the round-trip comparison
    -- Ororon and Qiqi (atk_support, crit INCLUDED because they are not
    dps/subdps) scored 15.25 median against the same benchmark as Aino and
    Xingqiu (atk_support, crit EXCLUDED) at 7.02, so the first pair pinned at
    the 1.3 clip while the second sat near 0.8, purely from which side of the
    crit rule their role landed on.

    Deliberately uniform across archetypes rather than fitted per archetype:
    with only 1-3 real builds behind most archetypes, per-archetype values would
    be fitting noise, and calibrating until everyone scores 1.0 would erase
    exactly the signal build_rv exists to carry.

    `main_stats` scores sands/goblet/circlet: 1.0 ideal, 0.6 acceptable, and
    anything unlisted scores MAIN_STAT_OFF_WEIGHT.
    """
    key: str
    description: str
    substat_weights: dict[str, float]
    benchmark_rv_excl_crit: float
    benchmark_rv_incl_crit: float
    er_requirement: float
    main_stats: dict[str, dict[str, float]] = field(default_factory=dict)


MAIN_STAT_OFF_WEIGHT = 0.2

# Weighted roll totals that score build_rv = 1.0. Measured medians across the
# 22 real builds in this account's GO export (2026-09-06): 6.8 excluding crit,
# 13.1 including it. ESTIMATE -- re-measure with tools/compare_roster.py if the
# account changes shape substantially.
BENCHMARK_RV_EXCL_CRIT = 7.0
BENCHMARK_RV_INCL_CRIT = 13.0

_ANY_ELEMENTAL_GOBLET = {k: 1.0 for k in ELEMENTAL_GOBLETS}

ARCHETYPES: dict[str, Archetype] = {
    "crit_dps": Archetype(
        key="crit_dps",
        description="On-field carry scaling off ATK and crit (Skirk, Clorinde, Arlecchino).",
        substat_weights={"atk_": 1.0, "atk": 0.35, "eleMas": 0.30, "enerRech_": 0.30,
                         "critRate_": 1.0, "critDMG_": 1.0,
                         "hp_": 0.0, "hp": 0.0, "def_": 0.0, "def": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.10,
        main_stats={"sands": {"atk_": 1.0, "eleMas": 0.6, "enerRech_": 0.6},
                    "goblet": {**_ANY_ELEMENTAL_GOBLET, "atk_": 0.6, "physical_dmg_": 0.6},
                    "circlet": {"critRate_": 1.0, "critDMG_": 1.0, "atk_": 0.6}},
    ),
    "em_driver": Archetype(
        key="em_driver",
        description="Reaction driver scaling off Elemental Mastery (Kuki Shinobu, Citlali).",
        substat_weights={"eleMas": 1.0, "enerRech_": 0.70, "atk_": 0.30, "atk": 0.10,
                         "critRate_": 0.30, "critDMG_": 0.30,
                         "hp_": 0.20, "hp": 0.10, "def_": 0.0, "def": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.50,
        main_stats={"sands": {"eleMas": 1.0, "enerRech_": 0.6, "atk_": 0.6},
                    "goblet": {"eleMas": 1.0, **{k: 0.6 for k in ELEMENTAL_GOBLETS}},
                    "circlet": {"eleMas": 1.0, "critRate_": 0.6, "critDMG_": 0.6}},
    ),
    "hp_scaler": Archetype(
        key="hp_scaler",
        description="Kit scales off Max HP (Furina, Layla, Barbara, Dahlia).",
        substat_weights={"hp_": 1.0, "hp": 0.40, "enerRech_": 0.60, "eleMas": 0.25,
                         "critRate_": 0.50, "critDMG_": 0.50,
                         "atk_": 0.10, "atk": 0.0, "def_": 0.0, "def": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.50,
        main_stats={"sands": {"hp_": 1.0, "enerRech_": 0.6},
                    "goblet": {"hp_": 1.0, **{k: 0.6 for k in ELEMENTAL_GOBLETS}},
                    "circlet": {"hp_": 1.0, "heal_": 1.0, "critRate_": 0.6, "critDMG_": 0.6}},
    ),
    "er_battery": Archetype(
        key="er_battery",
        description="Off-field unit whose job is uptime; ER breakpoint dominates (Fischl, Ororon).",
        substat_weights={"enerRech_": 1.0, "atk_": 0.45, "atk": 0.20, "eleMas": 0.40,
                         "critRate_": 0.35, "critDMG_": 0.35,
                         "hp_": 0.15, "hp": 0.0, "def_": 0.0, "def": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.60,
        main_stats={"sands": {"enerRech_": 1.0, "atk_": 0.6},
                    "goblet": {**_ANY_ELEMENTAL_GOBLET, "atk_": 0.6},
                    "circlet": {"critRate_": 1.0, "critDMG_": 1.0, "atk_": 0.6}},
    ),
    "atk_support": Archetype(
        key="atk_support",
        description="ATK-scaling off-field damage or buffing (Xingqiu, Yelan, Chevreuse).",
        substat_weights={"atk_": 1.0, "atk": 0.40, "enerRech_": 0.80, "eleMas": 0.30,
                         "critRate_": 0.45, "critDMG_": 0.45,
                         "hp_": 0.15, "hp": 0.0, "def_": 0.0, "def": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.60,
        main_stats={"sands": {"atk_": 1.0, "enerRech_": 1.0, "eleMas": 0.6},
                    "goblet": {**_ANY_ELEMENTAL_GOBLET, "atk_": 0.6},
                    "circlet": {"critRate_": 1.0, "critDMG_": 1.0, "atk_": 0.6}},
    ),
    "def_scaler": Archetype(
        key="def_scaler",
        description="Kit scales off DEF (Noelle, Gorou-likes). No current roster member uses it.",
        substat_weights={"def_": 1.0, "def": 0.40, "enerRech_": 0.60, "eleMas": 0.20,
                         "critRate_": 0.50, "critDMG_": 0.50,
                         "atk_": 0.10, "atk": 0.0, "hp_": 0.0, "hp": 0.0},
        benchmark_rv_excl_crit=BENCHMARK_RV_EXCL_CRIT,
        benchmark_rv_incl_crit=BENCHMARK_RV_INCL_CRIT,
        er_requirement=1.40,
        main_stats={"sands": {"def_": 1.0, "enerRech_": 0.6},
                    "goblet": {"def_": 1.0, **{k: 0.6 for k in ELEMENTAL_GOBLETS}},
                    "circlet": {"def_": 1.0, "critRate_": 0.6, "critDMG_": 0.6}},
    ),
}

# Only used by tools/migrate_roster.py to seed a first guess, which it flags
# `archetype_reviewed: false` so the user knows to check it. Never consulted at
# derivation time -- see this module's docstring for why.
ROLE_ARCHETYPE_SEED = {
    "dps": "crit_dps", "subdps": "atk_support", "support": "atk_support",
    "healer": "hp_scaler", "shielder": "hp_scaler",
}
