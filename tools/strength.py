"""Derive the five coarse artifact fields Invariant 7 allows, from real
per-artifact data.

This is the module the whole task exists to make possible, and the reason it
does NOT violate Invariant 7. That invariant forbids per-substat simulation in
the FIGHT MODEL, which runs millions of times per batch. Everything here runs
once per edit, offline, and its only output is the same five coarse numbers
engine.py has always read:

    build_rv, main_stat_weight, set_quality, crit_value, er_ok

Every formula is an ESTIMATE, like everything else calibrated in this project.
The requirement they DO have to meet is reproducibility: `derive()` takes an
optional `explain` list and appends a line for every step that moves a number,
the same observational-only pattern as engine.team_scores(explain=...), so a
future session can see why a character scored what they scored instead of
re-deriving it from scratch.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tools.archetypes import (ARCHETYPES, CHOOSABLE_SLOTS, MAIN_STAT_OFF_WEIGHT,
                              MAX_SUBSTAT_ROLL_5STAR, main_stat_value)
from tools.character_model import OwnedCharacter

# engine.char_offense only reads crit_value for these roles; for anyone else it
# must stay None or the engine silently ignores it.
CRIT_ROLES = ("dps", "subdps")
CRIT_SUBSTATS = ("critRate_", "critDMG_")

# Invariant 7's stated clip.
BUILD_RV_MIN, BUILD_RV_MAX = 0.3, 1.3

# nonartifact_er left at exactly this value means "not supplied yet", not "this
# character really has 100% ER". A large share of real ER comes from the weapon
# (Favonius, Sacrificial, The Widsith ...) and the GO export's weapons are
# placeholders -- re-confirmed 2026-09-06 by reading the export's top-level
# `weapons` array directly (tools.import_good.classify_weapons): 48 of 51
# equipped weapons are starter whites at a uniform Lv70/asc4/R1, and a GOOD
# weapon entry carries no substat key or value at ANY version, so the weapon's
# ER is unavailable by import even for the three real ones. A derived total
# built on the default is therefore a systematic UNDERESTIMATE. Deriving er_ok
# from it anyway produced 17 confident, wrong `False`s in the first round-trip
# comparison -- a breakpoint boolean flipped the wrong way on missing input is
# worse than no answer, since engine.py turns it straight into a flat
# ER_FAIL_OFFENSE_MULT.
ER_NOT_SUPPLIED = 1.0

# set_quality tiers. Matches the scale documented on Character.set_quality in
# models.py ("1.0 correct 4pc, 0.85 correct 2+2, 0.7 off-set"), with one extra
# rung for the common half-right case.
SET_QUALITY_4PC = 1.0
SET_QUALITY_TWO_GOOD_2PC = 0.85
SET_QUALITY_ONE_GOOD_2PC = 0.78
SET_QUALITY_OFF = 0.7

# A character missing artifact slots is penalised proportionally rather than
# flattered: their weighted roll total is simply smaller, because the absent
# pieces contribute nothing. No separate penalty constant -- the arithmetic
# already does it.

# Which fields this module is allowed to DECLINE on, and the vocabulary for
# saying so. Kept here rather than in build_roster because declining is a
# property of the derivation, not of what the caller does about it.
#
#   "derived"  -- computed from real data; trust it.
#   "declined" -- the inputs needed are missing, so the caller must substitute
#                 something and SAY SO. See build_roster._build_character and
#                 CLAUDE.md Invariant 7's "a derivation whose inputs are missing
#                 should decline, not guess".
DECLINABLE_FIELDS = ("er_ok", "set_quality")


@dataclass
class DerivedBuild:
    """The five coarse fields, plus the audit trail behind them."""
    build_rv: float
    main_stat_weight: float
    set_quality: float
    crit_value: float | None
    er_ok: bool
    er_derivable: bool = True
    set_quality_derivable: bool = True
    # Why set_quality declined / what it could have been, for the report and the
    # editor. `None` when it did not decline.
    set_quality_ceiling: float | None = None
    total_cr: float = 0.0
    total_cd: float = 0.0
    total_er: float = 1.0
    weighted_rv: float = 0.0
    n_pieces: int = 0
    explain: list[str] = field(default_factory=list)

    @property
    def declined(self) -> tuple[str, ...]:
        return tuple(f for f, ok in (("er_ok", self.er_derivable),
                                     ("set_quality", self.set_quality_derivable))
                     if not ok)


def _round(x: float, places: int = 4) -> float:
    """All derived numbers pass through here before reaching JSON. Fixed
    rounding is what makes the calculator byte-deterministic, which matters
    because its output feeds a CRN-based simulator: a value that wobbled in the
    last float bit between runs would desynchronise paired comparisons
    (Invariant 1) for a reason nobody would think to look for."""
    return round(x + 0.0, places)


# ---------------------------------------------------------------------------
# build_rv
# ---------------------------------------------------------------------------

def compute_build_rv(char: OwnedCharacter, exclude_crit: bool,
                     explain: list[str] | None = None) -> tuple[float, float]:
    """Weighted roll value against the archetype's benchmark.

    Roll value for one substat is `value / MAX_SUBSTAT_ROLL_5STAR[key]` -- a
    stat sitting at exactly one maximum roll scores 1.0. Each is multiplied by
    how much the archetype actually wants that stat, summed over every equipped
    piece, and divided by the archetype's benchmark.

    `exclude_crit` is the anti-double-counting rule: whenever the character
    also gets a `crit_value` (dps/subdps), crit substats are counted THERE and
    must not be counted here as well, or crit lands in char_offense twice --
    once through artifact_f and once through crit_f.

    Returns (clipped build_rv, raw weighted roll total).
    """
    arch = ARCHETYPES[char.archetype]
    weights = dict(arch.substat_weights)
    benchmark = (arch.benchmark_rv_excl_crit if exclude_crit
                 else arch.benchmark_rv_incl_crit)
    if exclude_crit:
        for k in CRIT_SUBSTATS:
            weights[k] = 0.0

    total = 0.0
    for piece in (char.artifacts or []):
        for key, value in sorted(piece.substats.items()):
            if not key:                       # unrolled slot on a +0 piece
                continue
            max_roll = MAX_SUBSTAT_ROLL_5STAR.get(key)
            if not max_roll:
                continue
            w = weights.get(key, 0.0)
            if w:
                total += (value / max_roll) * w

    rv = total / benchmark if benchmark else 0.0
    clipped = min(BUILD_RV_MAX, max(BUILD_RV_MIN, rv))
    if explain is not None:
        explain.append(
            f"build_rv: weighted rolls {total:.2f} / benchmark {benchmark} "
            f"({arch.key}{', crit excluded' if exclude_crit else ''}) = {rv:.3f} "
            f"-> clipped {clipped:.3f}")
    return clipped, total


# ---------------------------------------------------------------------------
# crit_value / er_ok  (totals shared between them)
# ---------------------------------------------------------------------------

def compute_stat_totals(char: OwnedCharacter,
                        explain: list[str] | None = None) -> tuple[float, float, float]:
    """(CR, CD, ER) as fractions, from artifact mains + substats plus the
    hand-entered non-artifact contribution.

    GOOD carries no ascension stat, and this account's export has 48 of 51
    characters holding starter white weapons, so the non-artifact half CANNOT
    be imported -- it is `nonartifact_crit` / `nonartifact_er` in
    characters.json. That is the one genuinely manual input in this pipeline.
    """
    cr = char.nonartifact_crit.get("cr", 0.05)
    cd = char.nonartifact_crit.get("cd", 0.50)
    er = char.nonartifact_er

    for piece in (char.artifacts or []):
        main_val = main_stat_value(piece.main, piece.level, piece.rarity) / 100.0
        if piece.main == "critRate_":
            cr += main_val
        elif piece.main == "critDMG_":
            cd += main_val
        elif piece.main == "enerRech_":
            er += main_val
        for key, value in sorted(piece.substats.items()):
            if key == "critRate_":
                cr += value / 100.0
            elif key == "critDMG_":
                cd += value / 100.0
            elif key == "enerRech_":
                er += value / 100.0

    if explain is not None:
        explain.append(f"totals: CR {cr:.1%}  CD {cd:.1%}  ER {er:.1%} "
                       f"(non-artifact base CR {char.nonartifact_crit.get('cr', 0.05):.1%} / "
                       f"CD {char.nonartifact_crit.get('cd', 0.50):.1%} / ER {char.nonartifact_er:.0%})")
    return cr, cd, er


def compute_crit_value(cr: float, cd: float, role: str,
                       explain: list[str] | None = None) -> float | None:
    """`1 + min(CR, 1) * CD` -- the average damage multiplier from crit, which
    is exactly what models.Character.crit_value documents and what
    engine.CRIT_VALUE_BASELINE = 2.0 is calibrated against (a 70/140 build
    lands at 1.98). Capping CR at 1.0 matters: overcapped crit rate is wasted
    in the game and must be wasted here too.

    None outside dps/subdps, because char_offense ignores it for other roles --
    returning a number there would be a value nothing reads."""
    if role not in CRIT_ROLES:
        if explain is not None:
            explain.append(f"crit_value: None (role={role}; char_offense only reads it for {CRIT_ROLES})")
        return None
    cv = 1.0 + min(cr, 1.0) * cd
    if explain is not None:
        explain.append(f"crit_value: 1 + min({cr:.3f},1) * {cd:.3f} = {cv:.3f} "
                       f"(baseline 2.0 = a 70/140 build)")
    return cv


def compute_er_ok(char: OwnedCharacter, er: float, requirement: float,
                  explain: list[str] | None = None) -> tuple[bool, bool]:
    """A breakpoint, never a slope (Invariant 7): below its ER requirement a
    rotation collapses and output roughly halves, which engine.py models as the
    flat ER_FAIL_OFFENSE_MULT rather than a gradient.

    Returns (er_ok, derivable). See ER_NOT_SUPPLIED for why the second value
    exists -- without the weapon's ER contribution this cannot be answered in
    general, and guessing `False` is actively harmful.

    But it can be answered in ONE direction, and that is worth taking. With
    nonartifact_er unsupplied, `er` is the artifact-only total, and every
    missing term (weapon secondary stat, kit passive) can only ADD ER -- none
    of them subtracts. So the total is a genuine FLOOR: if the floor already
    clears the requirement, `er_ok` is True no matter what the weapon turns out
    to be, and declining there would be declining on a question the data
    already settles. Only the other direction -- floor below the requirement --
    is genuinely undecidable, because the missing weapon could close the gap.
    """
    supplied = char.nonartifact_er != ER_NOT_SUPPLIED
    if supplied:
        ok = er >= requirement
        if explain is not None:
            explain.append(f"er_ok: {er:.1%} vs requirement {requirement:.0%} -> {ok}")
        return ok, True

    if er >= requirement:
        if explain is not None:
            explain.append(
                f"er_ok: TRUE, proven by the floor -- nonartifact_er is still the "
                f"{ER_NOT_SUPPLIED:.0%} default, so the weapon's ER is missing and "
                f"{er:.1%} is a lower bound; it already clears the {requirement:.0%} "
                f"requirement, and the missing terms can only add.")
        return True, True

    if explain is not None:
        explain.append(
            f"er_ok: NOT DERIVABLE -- nonartifact_er is still the "
            f"{ER_NOT_SUPPLIED:.0%} default, so the weapon's ER contribution "
            f"is missing and the artifact-only total ({er:.1%}) is a floor, not "
            f"an estimate. It sits {requirement - er:.1%} under the {requirement:.0%} "
            f"requirement -- a gap a weapon substat could easily close, so this "
            f"is undecidable rather than False.")
    return True, False


# ---------------------------------------------------------------------------
# main_stat_weight
# ---------------------------------------------------------------------------

def compute_main_stat_weight(char: OwnedCharacter,
                             explain: list[str] | None = None) -> float:
    """Mean over sands/goblet/circlet of how well each main stat matches the
    archetype: 1.0 ideal, 0.6 acceptable, MAIN_STAT_OFF_WEIGHT otherwise.

    Flower and plume are excluded because their mains are fixed (flat HP, flat
    ATK) -- scoring them would add a constant to every character and tell you
    nothing. A missing piece among the three scores 0, so an incomplete build
    is penalised rather than quietly averaged over fewer slots."""
    arch = ARCHETYPES[char.archetype]
    by_slot = {p.slot: p for p in (char.artifacts or [])}
    scores = []
    for slot in CHOOSABLE_SLOTS:
        piece = by_slot.get(slot)
        if piece is None:
            scores.append(0.0)
            if explain is not None:
                explain.append(f"main_stat[{slot}]: missing -> 0.00")
            continue
        table = arch.main_stats.get(slot, {})
        score = table.get(piece.main, MAIN_STAT_OFF_WEIGHT)
        scores.append(score)
        if explain is not None:
            explain.append(f"main_stat[{slot}]: {piece.main} -> {score:.2f}")
    out = sum(scores) / len(scores) if scores else 1.0
    if explain is not None:
        explain.append(f"main_stat_weight: mean{tuple(round(s, 2) for s in scores)} = {out:.3f}")
    return out


# ---------------------------------------------------------------------------
# set_quality
# ---------------------------------------------------------------------------

def _set_quality_for(counts: dict[str, int], preferred: set[str]) -> tuple[float, str]:
    """The tier this equipped-set census scores against this preference set."""
    good_4pc = [s for s, n in sorted(counts.items()) if n >= 4 and s in preferred]
    good_2pc = [s for s, n in sorted(counts.items()) if n >= 2 and s in preferred]
    if good_4pc:
        return SET_QUALITY_4PC, f"4pc {good_4pc[0]}"
    if len(good_2pc) >= 2:
        return SET_QUALITY_TWO_GOOD_2PC, f"2pc+2pc {good_2pc[0]}/{good_2pc[1]}"
    if len(good_2pc) == 1:
        return SET_QUALITY_ONE_GOOD_2PC, f"2pc {good_2pc[0]} + off-set filler"
    return SET_QUALITY_OFF, (
        f"nothing from preferred_sets{sorted(preferred) or ' (none listed)'} "
        f"in {sorted(counts)}")


def compute_set_quality(char: OwnedCharacter, explain: list[str] | None = None
                        ) -> tuple[float, bool, float | None]:
    """4pc of a preferred set, two preferred 2pcs, one preferred 2pc, or
    nothing. `preferred_sets` is the user's judgement (like kit_quality), not
    something derivable -- which set is right depends on the kit.

    Returns (set_quality, derivable, ceiling).

    An EMPTY `preferred_sets` used to score the off-set floor, and that
    conflated two genuinely different situations (fixed 2026-09-06, Task G2):

      - The character wears nothing at 2+ pieces of any set. Then no choice of
        preferred_sets could score above the floor, so 0.7 is a real
        measurement of a real off-set build and this DERIVES.
      - The character wears a clean 4pc, or two 2pcs, and we simply have not
        been told which sets are the right ones. Then 0.7 is not a measurement,
        it is a penalty for an unfilled config field -- the same mistake
        deriving `er_ok: False` from a missing weapon was. So it DECLINES, on
        the same rule, and the caller substitutes a visible fallback.

    `ceiling` is what the best possible choice of preferred_sets would have
    scored -- the size of the doubt, reported so a declined field can be
    triaged rather than just flagged.
    """
    preferred = set(char.preferred_sets)
    counts: dict[str, int] = {}
    for piece in (char.artifacts or []):
        counts[piece.set_key] = counts.get(piece.set_key, 0) + 1

    if preferred:
        out, why = _set_quality_for(counts, preferred)
        if explain is not None:
            explain.append(f"set_quality: {why} -> {out}")
        return out, True, None

    # No preference stated. The ceiling is what this exact equipped census
    # would score if every set on it were preferred; the floor is 0.7.
    ceiling, ceiling_why = _set_quality_for(counts, set(counts))
    if ceiling == SET_QUALITY_OFF:
        if explain is not None:
            explain.append(
                f"set_quality: {SET_QUALITY_OFF} -- no preferred_sets listed, but "
                f"nothing in {sorted(counts) or '(no artifacts)'} reaches 2 pieces "
                f"of any one set, so no preference could score above the off-set "
                f"floor. Derived, not defaulted.")
        return SET_QUALITY_OFF, True, None
    if explain is not None:
        explain.append(
            f"set_quality: NOT DERIVABLE -- preferred_sets is empty, and the "
            f"equipped pieces ({ceiling_why}) would score {ceiling} if those sets "
            f"are the right ones. Scoring the {SET_QUALITY_OFF} floor would be "
            f"penalising an unfilled config field, not a bad build. Falling back "
            f"to the hand value.")
    return SET_QUALITY_OFF, False, ceiling


# ---------------------------------------------------------------------------
# The whole thing
# ---------------------------------------------------------------------------

def derive(char: OwnedCharacter, explain: list[str] | None = None) -> DerivedBuild:
    """All five fields for one character with real artifact data.

    Callers must check `char.has_artifacts` first -- a character with none
    keeps their `unconverted` hand values instead (see build_roster), rather
    than being scored against an empty artifact set and coming out at the
    floor."""
    if explain is not None:
        explain.append(f"--- {char.name} ({char.role}/{char.archetype}, "
                       f"{len(char.artifacts or [])} pieces) ---")

    cr, cd, er = compute_stat_totals(char, explain)
    crit_value = compute_crit_value(cr, cd, char.role, explain)
    build_rv, weighted = compute_build_rv(char, exclude_crit=crit_value is not None,
                                          explain=explain)
    er_ok, er_derivable = compute_er_ok(char, er, char.effective_er_requirement(), explain)
    main_stat_weight = compute_main_stat_weight(char, explain)
    set_quality, set_derivable, set_ceiling = compute_set_quality(char, explain)
    return DerivedBuild(
        build_rv=_round(build_rv),
        main_stat_weight=_round(main_stat_weight),
        set_quality=_round(set_quality),
        crit_value=None if crit_value is None else _round(crit_value),
        er_ok=er_ok, er_derivable=er_derivable,
        set_quality_derivable=set_derivable,
        set_quality_ceiling=None if set_ceiling is None else _round(set_ceiling),
        total_cr=_round(cr), total_cd=_round(cd), total_er=_round(er),
        weighted_rv=_round(weighted), n_pieces=len(char.artifacts or []),
        explain=explain if explain is not None else [],
    )
