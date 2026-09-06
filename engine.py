"""Difficulty derivation, character/team power scoring, fight resolution.

All tuning constants live either in SimConfig (run-level knobs) or in the
TUNING block below (scale calibration). Nothing else in the codebase should
contain magic numbers about game balance.
"""

from __future__ import annotations

import itertools
import math

from models import Character, Opponent, Season, SimConfig

# ---------------------------------------------------------------------------
# TUNING: scale calibration (offense/sustain units are arbitrary but must be
# consistent between team scores and act requirements)
# ---------------------------------------------------------------------------

OFFENSE_REQ_SCALE = 1.35     # converts effective-HP-millions -> required offense units
SURVIVAL_REQ_BASE = 6.0      # baseline sustain requirement at enemy level 90
SURVIVAL_REQ_PER_LEVEL = 0.22
HEAVY_PRESSURE_MULT = 1.3
SURVIVAL_OBJECTIVE_MULT = 1.35

ROLE_OFFENSE_WEIGHT = {"dps": 1.0, "subdps": 0.65, "support": 0.35, "healer": 0.05, "shielder": 0.10}
ROLE_SUSTAIN_WEIGHT = {"dps": 0.1, "subdps": 0.1, "support": 0.5, "healer": 2.4, "shielder": 2.0}
SUPPORT_TEAM_AMP = 0.22      # each support amplifies team offense by up to this much
CRIT_VALUE_BASELINE = 2.0    # crit_value / baseline scales dps offense
ER_FAIL_OFFENSE_MULT = 0.80  # burst doesn't come up -> rotation collapses
MISSING_RANGED_PENALTY = 0.75   # aerial act with no ranged member
PYRO_SHIELD_HYDRO_BONUS = 0.2  # hydro member vs pyro shields
HYDRO_WARD_BREAK_BONUS = 0.2    # a hydro-reacting element vs Hydro-Warded targets (e.g. Act 8's
                                 # detection devices) -- mirrors PYRO_SHIELD_HYDRO_BONUS's shape
HARD_GATE_PENALTY = 0.3         # team has NONE of a boss's required reactions online (e.g.
                                 # Hiljetta needs Freeze or Overload or the fight is nearly
                                 # unwinnable) -- much harsher than the soft wants_* bonus, since
                                 # this models a real hard requirement, not a nice-to-have
NO_HEALER_SUSTAIN_FLOOR = 1.5   # sustain score of a team with zero healers/shielders
NEEDS_HEALER_PENALTY = 0.10     # e.g. Skirk with Finale of the Deep without a healer on the team
NO_DPS_OFFENSE_PENALTY = 0.85   # team has no on-field dps to actually carry the fight;
                                 # subdps/support can amplify a carry, not replace one;
                                 # this is a soft penalty because the team can still win if the opponent is weak enough
                                 # higher penalty means the team is more likely to lose if it has no dps
WEAK_EXTRA_DPS_PENALTY = 0.1    # the weaker of 2+ dps-role teammates -- only one can really be
                                 # on-field/rotating, so a second dps is mostly bench filler, not
                                 # real co-carry offense; low but nonzero so it's still worth
                                 # fielding a bad dps over leaving a slot empty

# Arcana-specific: an encounter with continuous, unhealable-by-shield HP loss
# (e.g. Lunar Arcanum I) -- a real Healer is mandatory, or a dps who sustains
# themself (SELF_HEAL_TAG, e.g. Arlecchino) can survive alone while everyone
# else on the team is running on borrowed time. Deliberately does NOT reuse
# has_healerish (healer+shielder) below -- a shield doesn't stop a continuous
# drain, per explicit user correction.
HP_DRAIN_TAG = "hp_drain"
HP_DRAIN_NO_SUSTAIN_MULT = 0.03      # neither a healer nor a self-healing dps -- crushes the
                                      # survival ratio toward the logistic floor rather than a
                                      # hard-coded p=0, so it still flows through normal resolution
HP_DRAIN_SELFHEAL_ONLY_PENALTY = 0.1 # only the self-healing dps reliably stays up; same shape
                                      # and magnitude as WEAK_EXTRA_DPS_PENALTY, applied to
                                      # everyone else's offense

# pairs that don't meaningfully amplify a carry's own damage: no reaction
# exists at all (dendro/anemo/geo barely interact with each other), or the
# reaction is real but too weak to bother crediting (dendro+pyro -> Burn,
# a slow low-value DoT rather than a hit multiplier)
UNHELPFUL_REACTION_PAIRS = {
    frozenset({"dendro", "cryo"}), frozenset({"dendro", "anemo"}),
    frozenset({"dendro", "geo"}), frozenset({"anemo", "geo"}),
    frozenset({"dendro", "pyro"}),
}

# pairs where the carry's own hits get directly multiplied (Melt/Vaporize --
# the two biggest amplifying reactions), buffed via Quicken (Aggravate buffs
# Electro, Spread buffs Dendro), or empowered by a persistent field (v6.7
# Stellar-Conduct: cryo+electro applied together buffs both elements' DMG
# and scales with application, on top of a 40% physical RES shred)
STRONG_REACTION_PAIRS = {
    frozenset({"pyro", "cryo"}), frozenset({"pyro", "hydro"}),
    frozenset({"dendro", "electro"}), frozenset({"cryo", "electro"}),
}
# element sets that deal their own big EM-scaling burst independent of who's
# on-field (Hyperbloom, Burgeon)
STRONG_REACTION_TRIPLES = [
    frozenset({"dendro", "hydro", "electro"}),
    frozenset({"dendro", "hydro", "pyro"}),
]
STRONG_REACTION_BONUS = 0.35    # well above the generic reaction_fit_bonus swing

# some bosses are only reliably beatable with a specific reaction (or one of
# a short list) online -- e.g. Hiljetta needs Freeze or Overload to stop her
# gaining armor, or the fight becomes near-unwinnable. Opponent tags in this
# map are a hard requirement (HARD_GATE_PENALTY applies if satisfying NONE
# of them), unlike wants_freeze/wants_electro_charged below which are a soft
# bonus on top of an otherwise-normal fight.
HARD_GATE_TAGS = {
    "requires_freeze": frozenset({"hydro", "cryo"}),
    "requires_overload": frozenset({"pyro", "electro"}),
}

# wants_lunar_charged is a hard gate of exactly the same severity
# (HARD_GATE_PENALTY), but it cannot live in the dict above: HARD_GATE_TAGS is
# keyed by an element pair and tested with `pair <= have`, i.e. element
# PRESENCE, while Lunar-Charged additionally requires a converter backed by an
# enabler or a second converter (see lunar_charge_active in team_scores). It
# stays special-cased there -- generalising the gate mechanism to "requires
# reaction R actually active" would be an abstraction over N=1, since every
# other reaction in this model is genuinely presence-only.
#
# These two names are DESCRIPTIVE metadata about that existing behaviour, not a
# new mechanism and not a balance constant: they exist so the places that need
# "every hard gate tag" -- policies._team_cost's scarcity premium, and the
# season editor's tag vocabulary -- share one source of truth instead of each
# re-listing the exception inline. Adding a genuinely new hard gate means
# editing team_scores; adding it here alone does nothing.
ACTIVATION_GATE_TAGS = frozenset({"wants_lunar_charged"})
ALL_HARD_GATE_TAGS = frozenset(HARD_GATE_TAGS) | ACTIVATION_GATE_TAGS

# plain hydro+electro is only ordinary Electro-Charged (not in
# STRONG_REACTION_PAIRS); it upgrades to the ATK-scaling Lunar-Charged
# reaction only with a character who actually has it to convert.
# Verified: only characters with the Moonsign Benediction passive --
# currently Ineffa, Columbina, and Flins (Columbina isn't in this roster) --
# can trigger the conversion at all; this is a hard requirement, not a
# soft bonus, so it's the tag that gates is_strong below.
LUNAR_CHARGE_TAG = "lunar_charge"

# Aino applies off-field Hydro specifically to feed a converter's uptime --
# verified she does NOT have the Moonsign Benediction passive herself, so
# she can't trigger Lunar-Charged alone. Kept as a separate tag from
# LUNAR_CHARGE_TAG so the gate stays accurate to who can actually trigger
# the reaction vs. who merely supports it.
LUNAR_CHARGE_ENABLER_TAG = "lunar_charge_enabler"

# a dps who sustains themself without needing a dedicated healer (e.g.
# Arlecchino heals off her own HP-cost kit) -- distinct from needs_healer,
# which flags the opposite dependency
SELF_HEAL_TAG = "self_heal"

# a support whose kit specifically buffs only certain elements (Chevreuse:
# pyro/electro RES shred + ATK%) pays off far harder when the whole team
# stays inside that element set than the flat SUPPORT_TEAM_AMP assumes.
# Verified: Chevreuse's RES shred specifically requires the team be
# EXCLUSIVELY Pyro/Electro (not just "has some") -- confirmed via her real
# kit text, which is why buff_elements is gated with a full-subset check
# (have <= buff_elements) rather than a presence check.
ELEMENT_LOCKED_TEAM_BONUS = 0.35

# A converter (LUNAR_CHARGE_TAG) plus BOTH a second converter AND an enabler
# (LUNAR_CHARGE_ENABLER_TAG) fielded together -- "stack every Lunar-Charge
# piece available", e.g. "Aino + Flins + Ineffa" -- is a named, confirmed
# synergy stronger than the minimum converter+backup that merely activates
# the tier at all (see the lunar-charge gate below). Small bonus on top of
# STRONG_REACTION_BONUS for the full stack.
LUNAR_CHARGE_FULL_STACK_BONUS = 0.10

# Citlali: kit-native Hydro/Pyro RES shred on enemies afflicted by Frozen or
# Melt (not artifact-dependent) -- a reaction-gated support bonus, same
# shape as PYRO_SHIELD_HYDRO_BONUS below but keyed to the carrier's own
# tag + a reaction check instead of an opponent tag. Named to this specific
# kit rather than generalised, since no other roster member shares this
# exact reaction-pair-OR shape yet -- extend rather than genericise if a
# future character needs something similar but different.
CITLALI_REACTION_TAG = "cryo_res_shred"
CITLALI_REACTION_BONUS = 0.15

# Hexerei: Secret Rite (v6.2 "Luna III"). Verified 2026-09-06 against live
# sources: a per-character permanent unlock ("Witch's Homework" quest), but the
# effect itself only fires with 2+ Hexerei characters in the same party. So it
# is a team-composition gate -- structurally the Lunar-Charge converter+backup
# rule rather than a flat per-character bonus -- and belongs here, not folded
# into kit_quality.
#
# tools/build_roster.py emits HEXEREI_TAG only for characters whose unlock is
# actually done on this account, so an un-unlocked Hexerei character correctly
# contributes nothing and this rule is inert until the quests are finished.
#
# Known Hexerei characters (see tools/character_model.HEXEREI_CHARACTERS):
# Albedo, Klee, Durin, Venti, Fischl, Razor, Sucrose, Mona, Varka, Nicole,
# Prune -- of which only Fischl and Mona are eligible for a hydro/electro/cryo
# season, so expect this to fire about as rarely as Chevreuse's element lock.
HEXEREI_TAG = "hexerei"
HEXEREI_MIN_MEMBERS = 2         # CONFIRMED: the rite needs a pair, not a solo
HEXEREI_PAIR_BONUS = 0.15       # ESTIMATE: same magnitude as CITLALI_REACTION_BONUS,
                                 # well under ELEMENT_LOCKED_TEAM_BONUS (0.35), since a
                                 # 2-member presence gate is far easier to satisfy than
                                 # Chevreuse's whole-team element lock

SURVIVAL_OFFENSE_FLOOR = 0.30   # min offense credit on a survival check -- zero DPS means
                                 # nothing dies, so the enemy pressure never lets up
SURVIVAL_OFFENSE_FULL_AT = 0.70 # off_ratio at which offense stops adding survival credit

# Brilliant Blessing reaction-upgrade bonus (between-act economy): a leveled
# (1-4) buff to one of the season's 3 elemental pairings. This is a separate,
# smaller layer from STRONG_REACTION_PAIRS above -- it applies whenever both
# elements are present on the fielded team (the blessing procs off any
# instance of the reaction happening in battle), not gated to the carry's own
# element like Invariant 8's tiers are. Exception: the hydro-electro pairing's
# blessing only covers plain Electro-Charged, not Lunar-Charged -- the two
# are different reactions in this model, and a team with a LUNAR_CHARGE_TAG
# member is presumed to be triggering Lunar-Charged instead.
# superlinear on purpose (per explicit user request): early levels are a
# taste, the real payoff is investing all the way to Lv.4 -- this rewards
# committing to one reaction rather than spreading flowers evenly across
# all three, and gives LookaheadEconomyPolicy's future-credit term (see
# policies.py) something real to be inclined toward. ESTIMATE, needs
# balancing -- indices are level 1..4.
REACTION_BLESSING_LEVEL_BONUS = (0.025, 0.05, 0.15, 0.25)


def season_reaction_pairs(season: Season) -> list[frozenset[str]]:
    """The 3 upgradable reaction pairings for a season -- every pairwise
    combination of its 3 allowed elements."""
    return [frozenset(pair) for pair in itertools.combinations(season.elements, 2)]


REACTION_DISPLAY_NAMES: dict[frozenset[str], str] = {
    frozenset({"hydro", "cryo"}): "Freeze",
    frozenset({"cryo", "electro"}): "Superconduct/Stellar-Conduct",
    frozenset({"hydro", "electro"}): "Electro-Charged/Lunar-Charged",
    frozenset({"pyro", "cryo"}): "Melt",
    frozenset({"pyro", "hydro"}): "Vaporize",
    frozenset({"dendro", "electro"}): "Aggravate/Spread",
    frozenset({"dendro", "hydro"}): "Bloom",
    frozenset({"pyro", "electro"}): "Overloaded",
}


def reaction_display_name(pair: frozenset[str]) -> str:
    return REACTION_DISPLAY_NAMES.get(pair, "/".join(sorted(pair)).title())


# ---------------------------------------------------------------------------
# Character power
# ---------------------------------------------------------------------------

# 5-star kits simply hit harder than 4-star kits at equal investment (bigger
# base multipliers, more scaling talents) -- this is a baseline gap
# independent of constellation, applied to offense only: 4-star healers/
# shielders are frequently just as good as 5-star ones, so the gap is a
# dps/subdps-scaling story, not a universal one. ESTIMATE.
RARITY_OFFENSE_MULT = {5: 1.0, 4: 0.80}

# Constellations are not uniform value, and the gap between rarities is
# large, not incremental: a 5-star C6 is frequently build-defining (new
# multipliers, mechanic changes), while a 4-star C6 is a good-not-transformative
# capstone. Per explicit user guidance: reward C1/C2/C6 most (5-star C6
# hardest of all), C4/C5 least. Tuples are marginal per-level bonus, index 0
# = C0 (always 0, baseline); cumulative bonus at level N is the sum of
# indices 0..N. ESTIMATE, needs balancing.
CONS_BONUS_5STAR = (0.0, 0.18, 0.12, 0.06, 0.03, 0.03, 0.35)
CONS_BONUS_4STAR = (0.0, 0.05, 0.05, 0.04, 0.04, 0.04, 0.20)


def _constellation_multiplier(c: Character) -> float:
    table = CONS_BONUS_5STAR if c.rarity == 5 else CONS_BONUS_4STAR
    return 1.0 + sum(table[:c.constellation + 1])


# char_offense/char_sustain are pure functions of a Character's build fields
# alone (no opponent, no run state, no RNG), and those fields never change
# after a Character enters a simulate_many batch -- the only mutation site
# (test_anchors.py's whale()/scuffed()) mutates a copy.deepcopy'd roster
# before any scoring ever touches it, never after. But they're called with
# extreme frequency: every _quick_score sort and _team_cost tiebreak
# recomputes them from scratch for the same ~30 roster characters over and
# over (profiled: char_offense alone was the single largest tottime
# contributor in the codebase, ~1.1M calls/20 runs against a ~30-character
# roster). Memoized here the same way ScoreCache memoizes the pricier
# team_scores; keyed by id(c) with the Character itself held in the cache
# value (not just the float) so the object can never be garbage-collected --
# and therefore its id() can never be reused for a different live Character
# -- while its cache entry exists. Never evicted: this is a short-lived
# batch CLI process, and the distinct-Character count is bounded by roster
# size (tens), not run count.
_OFFENSE_CACHE: dict[int, tuple[Character, float]] = {}
_SUSTAIN_CACHE: dict[int, tuple[Character, float]] = {}


def char_offense(c: Character) -> float:
    """Single-character offensive contribution in abstract units."""
    hit = _OFFENSE_CACHE.get(id(c))
    if hit is not None:
        return hit[1]
    level_f = c.level / 90.0
    talent_f = (c.talent_avg / 10.0) ** 1.5          # talents scale superlinearly
    artifact_f = c.build_rv * c.main_stat_weight * c.set_quality
    crit_f = 1.0
    if c.crit_value is not None and c.role in ("dps", "subdps"):
        crit_f = c.crit_value / CRIT_VALUE_BASELINE
    cons_f = _constellation_multiplier(c)
    rarity_f = RARITY_OFFENSE_MULT.get(c.rarity, 1.0)
    base = 10.0 * ROLE_OFFENSE_WEIGHT[c.role]
    out = (base * level_f * talent_f * c.weapon_quality * artifact_f * crit_f
           * cons_f * rarity_f * c.kit_quality)
    if not c.er_ok:
        out *= ER_FAIL_OFFENSE_MULT
    _OFFENSE_CACHE[id(c)] = (c, out)
    return out


def char_sustain(c: Character) -> float:
    """Single-character sustain (healing/shielding/mitigation) contribution."""
    hit = _SUSTAIN_CACHE.get(id(c))
    if hit is not None:
        return hit[1]
    level_f = c.level / 90.0
    talent_f = c.talent_avg / 10.0
    artifact_f = 0.5 + 0.5 * c.build_rv               # sustain is less build-sensitive
    # kit_quality applies to BOTH channels, unlike rarity/constellation
    # (Invariant 9, offense-only). A kit can be dated at healing just as it can
    # at damage, and a healer's ROLE_OFFENSE_WEIGHT of 0.05 means an
    # offense-only version would have had almost no way to say so.
    out = (4.0 * ROLE_SUSTAIN_WEIGHT[c.role] * level_f * talent_f * artifact_f
           * c.kit_quality)
    _SUSTAIN_CACHE[id(c)] = (c, out)
    return out


# ---------------------------------------------------------------------------
# Act difficulty (two scalars)
# ---------------------------------------------------------------------------

def def_multiplier(char_level: int, enemy_level: int) -> float:
    """Fraction of damage that gets through enemy DEF (standard formula, no shred)."""
    return (char_level + 100) / ((char_level + 100) + (enemy_level + 100))


def act_requirements(opponent: Opponent, cfg: SimConfig) -> tuple[float, float]:
    """Return (offense_req, survival_req) for a specific opponent."""
    dmult = def_multiplier(cfg.reference_level, opponent.enemy_level)
    effective_hp = opponent.total_hp / dmult
    spread = 1.0 + 0.04 * max(0, opponent.enemy_count - 1) * (0.5 if "grouped" in opponent.tags else 1.0)
    offense_req = effective_hp * spread * OFFENSE_REQ_SCALE

    survival_req = SURVIVAL_REQ_BASE + SURVIVAL_REQ_PER_LEVEL * (opponent.enemy_level - 90)
    if "heavy_pressure" in opponent.tags:
        survival_req *= HEAVY_PRESSURE_MULT
    if opponent.objective == "survival":
        survival_req *= SURVIVAL_OBJECTIVE_MULT
    survival_req *= cfg.survival_scale
    return offense_req, survival_req


# ---------------------------------------------------------------------------
# Team scoring
#
# team_scores() is the cacheable, run-independent baseline: everything that
# only depends on the roster's builds and the opponent, never on how far
# into a run we are. Blessing Level and reaction-upgrade state are run-scoped
# (they grow as the shop phase spends Fantasia Flowers act by act), so they
# live in apply_blessing_state() instead, applied *after* the cache lookup --
# safe because both are pure scalar multipliers, and multiplication is
# associative.
# ---------------------------------------------------------------------------

def _resonance(elements: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in elements:
        counts[e] = counts.get(e, 0) + 1
    return counts


def team_scores(team: tuple[Character, ...], opponent: Opponent, cfg: SimConfig,
                explain: list[str] | None = None
                ) -> tuple[float, float, frozenset[str]]:
    """Return (offense, sustain, elements_present) for a 4-character team
    against an opponent, before any run-scoped blessing state is applied.

    `explain`, if given a list, gets a human-readable line appended after
    every step that changes offense or sustain -- purely observational
    (diagnostics/trace tooling only), never read back into the computation,
    so passing it can't change the returned numbers. This is the same
    function/same branches either way, not a forked copy of the math."""
    offense = 0.0
    sustain = 0.0
    n_supports = 0
    elements = []
    tags: set[str] = set()
    has_healerish = False
    has_dps = False

    def note(msg_fn) -> None:
        if explain is not None:
            explain.append(msg_fn())

    # only one dps-role character can really be on-field/rotating; a second
    # (or third) one is mostly there to fill the 4-slot minimum, not to
    # meaningfully co-carry -- dock the weaker one(s) hard rather than take
    # a flat team-wide cut, so a bad extra dps is harmless filler instead of
    # phantom offense
    dps_members = [c for c in team if c.role == "dps"]
    dps_by_strength = sorted(dps_members, key=char_offense, reverse=True)
    weak_extra_dps = {c.name for c in dps_by_strength[1:]}
    if weak_extra_dps:
        note(lambda: f"multi-dps: {sorted(weak_extra_dps)} docked to x{WEAK_EXTRA_DPS_PENALTY} "
            f"(weaker than {[c.name for c in dps_members if c.name not in weak_extra_dps]})")

    # HP-drain gate (see HP_DRAIN_TAG above)
    hp_drain_active = HP_DRAIN_TAG in opponent.tags
    hp_drain_has_healer = hp_drain_active and any(c.role == "healer" for c in team)
    hp_drain_self_healers = ({c.name for c in team if SELF_HEAL_TAG in c.tags}
                             if hp_drain_active else set())
    hp_drain_penalize_rest = hp_drain_active and not hp_drain_has_healer and bool(hp_drain_self_healers)
    hp_drain_impossible = hp_drain_active and not hp_drain_has_healer and not hp_drain_self_healers
    if hp_drain_penalize_rest:
        note(lambda: f"hp_drain: no healer, self-heal only ({sorted(hp_drain_self_healers)}) -- "
            f"rest of team docked to x{HP_DRAIN_SELFHEAL_ONLY_PENALTY}")
    elif hp_drain_impossible:
        note(lambda: "hp_drain: no healer and no self-heal dps -- effectively unsurvivable")

    for c in team:
        o = char_offense(c)
        s = char_sustain(c)
        if c.name in weak_extra_dps:
            o *= WEAK_EXTRA_DPS_PENALTY
        if hp_drain_penalize_rest and c.name not in hp_drain_self_healers:
            o *= HP_DRAIN_SELFHEAL_ONLY_PENALTY
        member_f = 1.0
        if c.is_opening:
            member_f *= 1.0 + cfg.opening_blessing_bonus
        if c.is_special_guest:
            member_f *= 1.0 + cfg.opening_blessing_bonus  # guest buffs count double-ish
        offense += o * member_f
        sustain += s * member_f
        if c.role in ("support",):
            n_supports += 1
        if c.role in ("healer", "shielder"):
            has_healerish = True
        if c.role == "dps":
            has_dps = True
        elements.append(c.element)
        tags.update(c.tags)

    have = set(elements)
    note(lambda: f"raw member sum: offense={offense:.2f} sustain={sustain:.2f} elements={sorted(have)}")

    # supports amplify the team's damage rather than dealing it
    offense *= 1.0 + SUPPORT_TEAM_AMP * n_supports
    if n_supports:
        note(lambda: f"support amp (n_supports={n_supports}): x{1.0 + SUPPORT_TEAM_AMP * n_supports:.3f} -> offense={offense:.2f}")

    # element-locked supports (e.g. Chevreuse: pyro/electro RES shred + ATK%)
    # only pay off their headline effect when the whole team stays inside
    # the elements their kit actually buffs -- outside that their kit is
    # still fine (hence the flat SUPPORT_TEAM_AMP above never goes away),
    # but the team-composition payoff specifically doesn't apply
    for c in team:
        if c.role == "support" and c.buff_elements:
            if have <= set(c.buff_elements):
                offense *= 1.0 + ELEMENT_LOCKED_TEAM_BONUS
                note(lambda: f"{c.name} element-lock ({sorted(c.buff_elements)} covers team): "
                    f"x{1.0 + ELEMENT_LOCKED_TEAM_BONUS} -> offense={offense:.2f}")
            else:
                note(lambda: f"{c.name} element-lock: NOT satisfied (team has {sorted(have)}, "
                    f"needs <= {sorted(c.buff_elements)}) -- no bonus")

    citlali_members = [c for c in team if CITLALI_REACTION_TAG in c.tags]
    if citlali_members:
        reaction_ok = frozenset({"hydro", "cryo"}) <= have or frozenset({"pyro", "cryo"}) <= have
        if reaction_ok:
            offense *= 1.0 + CITLALI_REACTION_BONUS
            note(lambda: f"{citlali_members[0].name} reaction-gated shred (Freeze/Melt present): "
                f"x{1.0 + CITLALI_REACTION_BONUS} -> offense={offense:.2f}")
        else:
            note(lambda: f"{citlali_members[0].name} reaction-gated shred: NOT satisfied "
                f"(no Freeze/Melt in {sorted(have)}) -- no bonus")

    # Hexerei: Secret Rite -- a team-composition gate, not a per-character buff
    # (see HEXEREI_TAG above). Sits here alongside the other named kit rules
    # rather than inside the reaction tiers, because it is not a reaction: it
    # keys off who is on the team, not off which elements are present.
    hexerei_members = [c for c in team if HEXEREI_TAG in c.tags]
    if len(hexerei_members) >= HEXEREI_MIN_MEMBERS:
        offense *= 1.0 + HEXEREI_PAIR_BONUS
        note(lambda: f"Hexerei: Secret Rite active "
            f"({sorted(c.name for c in hexerei_members)}): "
            f"x{1.0 + HEXEREI_PAIR_BONUS} -> offense={offense:.2f}")
    elif hexerei_members:
        note(lambda: f"Hexerei: only {hexerei_members[0].name} on the team; the "
            f"rite needs {HEXEREI_MIN_MEMBERS}+ -- no bonus")

    # elemental resonance (2+ of the same element)
    res = _resonance(elements)
    if any(v >= 2 for v in res.values()):
        offense *= 1.0 + cfg.resonance_bonus
        note(lambda: f"resonance ({res}): x{1.0 + cfg.resonance_bonus} -> offense={offense:.2f}")

    # reaction fit vs opponent tags
    if "wants_freeze" in opponent.tags and {"hydro", "cryo"} <= have:
        offense *= 1.0 + cfg.reaction_fit_bonus
        note(lambda: f"wants_freeze satisfied: x{1.0 + cfg.reaction_fit_bonus} -> offense={offense:.2f}")
    if "wants_electro_charged" in opponent.tags and {"hydro", "electro"} <= have:
        offense *= 1.0 + cfg.reaction_fit_bonus
        note(lambda: f"wants_electro_charged satisfied: x{1.0 + cfg.reaction_fit_bonus} -> offense={offense:.2f}")
    # generic multi-element synergy: only credit it if the carry's own
    # element actually has a worthwhile reaction with something else on the
    # team -- diversity alone doesn't help if none of it reacts with the
    # character actually dealing the damage. "The carry" must be the
    # STRONGEST dps (dps_by_strength[0], same ranking weak_extra_dps above
    # already uses to decide who gets docked) -- not just whichever dps
    # happens to come first in `team`'s tuple order. team is logically a
    # SET of 4 characters (ScoreCache._base's cache key sorts by name,
    # treating every ordering of the same 4 as identical), so team_scores
    # must give the same result regardless of order; `next(c.element for c
    # in team if ...)` silently broke that for any team with 2+ dps-role
    # members, since which one happened to be encountered first depended on
    # incidental iteration order (e.g. which quick_score-sorted pool
    # produced the combination). Confirmed as a real, order-dependent
    # correctness bug (not a hypothetical): a two-dps team's offense against
    # a wants_lunar_charged boss came out ~3.3x apart (33.2 vs 9.97) purely
    # from which of the two dps got iterated first.
    carry_element = dps_by_strength[0].element if dps_by_strength else None
    is_strong = any(trip <= have for trip in STRONG_REACTION_TRIPLES)
    if not is_strong and carry_element is not None:
        is_strong = any(frozenset({carry_element, e}) in STRONG_REACTION_PAIRS
                        for e in have if e != carry_element)
    lunar_charge_members = [c for c in team if LUNAR_CHARGE_TAG in c.tags]
    enabler_members = [c for c in team if LUNAR_CHARGE_ENABLER_TAG in c.tags]
    # A lone converter cannot trigger Lunar-Charged by themself -- confirmed
    # by the user: it needs an enabler alongside the carry (e.g. Aino), or a
    # second converter. This used to be a separate "stacked" bonus applied
    # on top of an already-active lone-converter tier; it's now the
    # activation condition itself, since a lone converter no longer gets
    # anything beyond the plain Electro-Charged generic tier below.
    lunar_charge_stacked = bool(lunar_charge_members) and (
        len(lunar_charge_members) >= 2 or bool(enabler_members))
    lunar_charge_active = False
    if not is_strong and {"hydro", "electro"} <= have and lunar_charge_stacked:
        is_strong = True
        lunar_charge_active = True

    if is_strong:
        tier = "lunar_charge" if lunar_charge_active else "STRONG"
        offense *= 1.0 + STRONG_REACTION_BONUS
        note(lambda: f"reaction tier: {tier} (carry={carry_element}, elements={sorted(have)}): "
            f"x{1.0 + STRONG_REACTION_BONUS} -> offense={offense:.2f}")
        if lunar_charge_active and len(lunar_charge_members) >= 2 and enabler_members:
            offense *= 1.0 + LUNAR_CHARGE_FULL_STACK_BONUS
            note(lambda: f"lunar_charge full stack (converters={[c.name for c in lunar_charge_members]}, "
                f"enablers={[c.name for c in enabler_members]}): "
                f"x{1.0 + LUNAR_CHARGE_FULL_STACK_BONUS} -> offense={offense:.2f}")
    elif carry_element is None:
        if len(have) >= 2:
            offense *= 1.0 + 0.5 * cfg.reaction_fit_bonus
            note(lambda: f"reaction tier: generic (no dps carry, {len(have)} elements): "
                f"x{1.0 + 0.5 * cfg.reaction_fit_bonus} -> offense={offense:.2f}")
        else:
            note(lambda: "reaction tier: none (no dps carry, <2 elements)")
    else:
        has_synergy = any(frozenset({carry_element, e}) not in UNHELPFUL_REACTION_PAIRS
                          for e in have if e != carry_element)
        if has_synergy:
            offense *= 1.0 + 0.5 * cfg.reaction_fit_bonus
            note(lambda: f"reaction tier: generic (carry={carry_element} has synergy in {sorted(have)}): "
                f"x{1.0 + 0.5 * cfg.reaction_fit_bonus} -> offense={offense:.2f}")
        else:
            note(lambda: f"reaction tier: UNHELPFUL (carry={carry_element}, elements={sorted(have)}) -- no bonus")

    # matchup penalties / bonuses
    if "aerial" in opponent.tags:
        # some aerial fights have hydro-elemental weak points (e.g. Act 8's
        # Hydro-Warded detection devices) -- a ranged HYDRO attacker doesn't
        # actually help, since a hit of the same element the target is
        # already carrying doesn't react
        ranged_members = [c for c in team if "ranged" in c.tags]
        if "aerial_hydro" in opponent.tags:
            ranged_members = [c for c in ranged_members if c.element != "hydro"]
        if not ranged_members:
            offense *= MISSING_RANGED_PENALTY
            note(lambda: f"aerial, no qualifying ranged member: x{MISSING_RANGED_PENALTY} -> offense={offense:.2f}")
    if "shielded_pyro" in opponent.tags and "hydro" in have:
        offense *= 1.0 + PYRO_SHIELD_HYDRO_BONUS
        note(lambda: f"shielded_pyro + hydro present: x{1.0 + PYRO_SHIELD_HYDRO_BONUS} -> offense={offense:.2f}")
    if "aerial_hydro" in opponent.tags and {"pyro", "cryo", "electro"} & have:
        offense *= 1.0 + HYDRO_WARD_BREAK_BONUS
        note(lambda: f"aerial_hydro ward-break element present: x{1.0 + HYDRO_WARD_BREAK_BONUS} -> offense={offense:.2f}")

    # hard reaction gates: some bosses are only reliably beatable with a
    # specific reaction (or one of a short list) online (see HARD_GATE_TAGS)
    gate_tags = [t for t in HARD_GATE_TAGS if t in opponent.tags]
    if gate_tags:
        gate_satisfied = any(HARD_GATE_TAGS[t] <= have for t in gate_tags)
        if not gate_satisfied:
            offense *= HARD_GATE_PENALTY
            note(lambda: f"hard gate {gate_tags} NOT satisfied (have={sorted(have)}): "
                f"x{HARD_GATE_PENALTY} -> offense={offense:.2f}")
        else:
            note(lambda: f"hard gate {gate_tags} satisfied (have={sorted(have)}) -- no penalty")

    # wants_lunar_charged: a boss (currently Knuckle Duckle, act 3) that's
    # very, very difficult without Lunar-Charged damage specifically --
    # confirmed by the user. Same severity as HARD_GATE_TAGS above (reuses
    # HARD_GATE_PENALTY per Invariant 2 rather than adding a third
    # location for the same kind of number), but kept as its own check
    # rather than folded into the HARD_GATE_TAGS dict: that dict only tests
    # elemental presence (`pair <= have`), which isn't enough here -- a team
    # can have hydro+electro present and still only be doing plain
    # Electro-Charged if no LUNAR_CHARGE_TAG holder is stacked with backup
    # (see lunar_charge_active above), so this needs the same
    # character-tag-aware check the reaction tier itself uses.
    if "wants_lunar_charged" in opponent.tags:
        if not lunar_charge_active:
            offense *= HARD_GATE_PENALTY
            note(lambda: f"wants_lunar_charged NOT satisfied (elements={sorted(have)}, "
                f"converters={[c.name for c in lunar_charge_members]}, "
                f"enablers={[c.name for c in enabler_members]}): "
                f"x{HARD_GATE_PENALTY} -> offense={offense:.2f}")
        else:
            note(lambda: "wants_lunar_charged satisfied -- no penalty")

    # anti-synergy: two on-field carries fight for field time
    n_onfield = sum(1 for c in team if "on_field" in c.tags)
    if n_onfield >= 2:
        mult = 1.0 - cfg.anti_synergy_penalty * (n_onfield - 1)
        offense *= mult
        note(lambda: f"anti-synergy (n_onfield={n_onfield}): x{mult:.3f} -> offense={offense:.2f}")

    # dependency: units that need a healer
    if any("needs_healer" in c.tags for c in team) and not has_healerish:
        offense *= 1.0 - NEEDS_HEALER_PENALTY
        note(lambda: f"needs_healer unmet: x{1.0 - NEEDS_HEALER_PENALTY} -> offense={offense:.2f}")

    # no dedicated carry: subdps/support alone can't sustain real damage uptime
    if not has_dps:
        offense *= (1 - NO_DPS_OFFENSE_PENALTY)
        note(lambda: f"no dps role on team: x{1 - NO_DPS_OFFENSE_PENALTY} -> offense={offense:.2f}")

    if not has_healerish:
        sustain = max(sustain, 0.0) + NO_HEALER_SUSTAIN_FLOOR
        note(lambda: f"no healer/shielder: sustain floored to {sustain:.2f}")

    if hp_drain_impossible:
        # neither a real healer nor a self-sustaining dps -- own tankiness
        # doesn't matter against a continuous drain, so this overrides even
        # the no-healer floor above
        sustain *= HP_DRAIN_NO_SUSTAIN_MULT
        note(lambda: f"hp_drain impossible: sustain x{HP_DRAIN_NO_SUSTAIN_MULT} -> {sustain:.2f}")

    note(lambda: f"final: offense={offense:.2f} sustain={sustain:.2f}")
    return offense, sustain, frozenset(have)


def apply_blessing_state(team: tuple[Character, ...], offense: float, sustain: float,
                         elements_present: frozenset[str], cfg: SimConfig,
                         blessing_level: int, reaction_levels: dict[frozenset[str], int],
                         explain: list[str] | None = None
                         ) -> tuple[float, float]:
    """Pure scalar-multiplier layer on top of team_scores()'s cacheable
    baseline -- safe to call repeatedly against the same cached
    (offense, sustain) with different run-scoped blessing state.

    `explain` is the same purely-observational hook as team_scores()'s."""
    def note(msg_fn) -> None:
        if explain is not None:
            explain.append(msg_fn())

    blessing_f = 1.0 + cfg.blessing_power_per_level * blessing_level
    offense *= blessing_f
    sustain *= blessing_f
    if blessing_level:
        note(lambda: f"blessing level {blessing_level}: x{blessing_f:.3f} -> offense={offense:.2f} sustain={sustain:.2f}")

    electro_charged_pair = frozenset({"hydro", "electro"})
    for pair, level in reaction_levels.items():
        if level <= 0 or not (pair <= elements_present):
            continue
        if pair == electro_charged_pair and any(LUNAR_CHARGE_TAG in c.tags for c in team):
            note(lambda: f"{reaction_display_name(pair)} blessing L{level}: skipped (team triggers Lunar-Charged instead)")
            continue  # the Electro-Charged blessing doesn't cover Lunar-Charged
        mult = 1.0 + REACTION_BLESSING_LEVEL_BONUS[min(level, len(REACTION_BLESSING_LEVEL_BONUS)) - 1]
        offense *= mult
        note(lambda: f"{reaction_display_name(pair)} blessing L{level}: x{mult:.3f} -> offense={offense:.2f}")

    return offense, sustain


# ---------------------------------------------------------------------------
# Fight resolution
# ---------------------------------------------------------------------------

def _resolve_probability(off: float, sus: float, opponent: Opponent,
                         cfg: SimConfig) -> tuple[float, bool, float, float, float | None]:
    """Turn a final (offense, sustain) pair into
    (p_win, stella, off_ratio, sus_ratio, off_credit).

    `off_credit` is None on a non-survival fight (off_ratio itself is what
    gates the outcome there, uncapped). On a survival fight, `off_ratio` can
    run arbitrarily high (a strong team's raw offense far exceeds what a
    survival check needs) but only ever contributes up to `off_credit` --
    the actual, capped multiplier `ratio` is computed from below (Invariant
    3) -- so a trace/diagnostic printing bare `off_ratio` on a survival
    fight reliably looks like a scoring bug (high offense, low p) when nothing
    is wrong. `off_credit` is returned so callers can show what was actually
    used instead of (or alongside) the uncapped ratio."""
    off_req, sus_req = act_requirements(opponent, cfg)
    off_ratio = off / off_req
    sus_ratio = sus / sus_req

    if opponent.objective == "survival":
        # a team that can't kill anything can't shorten the fight, so weak
        # offense drags the survival ratio down hard; a merely functional
        # amount of offense (off_ratio up to SURVIVAL_OFFENSE_FULL_AT) is
        # enough to stop being a liability, same as before that point.
        off_credit = min(1.0, SURVIVAL_OFFENSE_FLOOR +
                         (1.0 - SURVIVAL_OFFENSE_FLOOR) / SURVIVAL_OFFENSE_FULL_AT * off_ratio)
        ratio = sus_ratio * off_credit
    else:
        # offense-gated, but poor sustain drags you down softly
        off_credit = None
        ratio = off_ratio * min(1.0, 0.6 + 0.4 * sus_ratio)

    p = 1.0 / (1.0 + math.exp(-cfg.logistic_k * (ratio - 1.0)))
    stella = off_ratio >= cfg.stella_ratio
    return p, stella, off_ratio, sus_ratio, off_credit


def win_probability(team: tuple[Character, ...], opponent: Opponent, cfg: SimConfig,
                    blessing_level: int = 0,
                    reaction_levels: dict[frozenset[str], int] | None = None
                    ) -> tuple[float, bool, float, float, float | None]:
    """Return (p_win, stella_expected, offense_ratio, survival_ratio, off_credit).
    See `_resolve_probability` for what `off_credit` means (None outside a
    survival fight).

    Standalone convenience wrapper (no ScoreCache needed) -- mainly for
    direct testing. The run loop goes through ScoreCache.evaluate instead so
    the expensive per-character/per-team math in team_scores() gets memoised.
    """
    off, sus, have = team_scores(team, opponent, cfg)
    off, sus = apply_blessing_state(team, off, sus, have, cfg, blessing_level,
                                    reaction_levels or {})
    return _resolve_probability(off, sus, opponent, cfg)


# ---------------------------------------------------------------------------
# Memoised scoring for the policy search.
#
# Only team_scores() -- the blessing-independent baseline -- is cached, keyed
# by (sorted team names, id(opponent)) same as before. Opponent instances are
# created once in load_season and reused for the whole run, so id() is a
# stable, cheap key. Blessing Level and reaction-upgrade levels change during
# a run (that's the whole point of the between-act economy), so they're
# tracked as ambient state on the cache (set once per act via
# set_blessing_state) and applied fresh on every evaluate() call -- cheap,
# since it's just two scalar multiplications and a logistic call, not the
# combinatorial team search the cache exists to amortise.
# ---------------------------------------------------------------------------

class ScoreCache:
    def __init__(self, season: Season, cfg: SimConfig):
        self.season = season
        self.cfg = cfg
        self._blessing_level = 0
        self._reaction_levels: dict[frozenset[str], int] = {}
        self._cache: dict[tuple, tuple[float, float, frozenset[str]]] = {}

    def set_blessing_state(self, blessing_level: int,
                           reaction_levels: dict[frozenset[str], int]) -> None:
        """Call once per act, before any selection/evaluation happens for
        that act, using state accumulated by the *previous* act's shop
        phase -- boons bought after clearing act N apply starting act N+1."""
        self._blessing_level = blessing_level
        self._reaction_levels = reaction_levels

    def _base(self, team: tuple[Character, ...], opponent: Opponent):
        key = (tuple(sorted(c.name for c in team)), id(opponent))
        hit = self._cache.get(key)
        if hit is None:
            hit = team_scores(team, opponent, self.cfg)
            self._cache[key] = hit
        return hit

    def evaluate(self, team: tuple[Character, ...], opponent: Opponent,
                blessing_level: int | None = None,
                reaction_levels: dict[frozenset[str], int] | None = None):
        """Evaluate a team against an opponent under the cache's current
        ambient blessing state, or under explicit overrides for one-off
        hypothetical comparisons (used by the economy lookahead policy to
        ask 'what if I upgrade this reaction' without mutating shared state
        mid-decision)."""
        off, sus, have = self._base(team, opponent)
        lvl = self._blessing_level if blessing_level is None else blessing_level
        rl = self._reaction_levels if reaction_levels is None else reaction_levels
        off, sus = apply_blessing_state(team, off, sus, have, self.cfg, lvl, rl)
        return _resolve_probability(off, sus, opponent, self.cfg)

    def explain(self, team: tuple[Character, ...], opponent: Opponent,
               blessing_level: int | None = None,
               reaction_levels: dict[frozenset[str], int] | None = None
               ) -> tuple[float, bool, float, float, list[str], float | None]:
        """Same computation as evaluate(), plus the step-by-step decomposition
        (diagnostics/trace tooling only). Recomputed outside self._cache
        rather than reusing a cache hit, so the explain log is always fully
        populated regardless of whether this exact team/opponent pair was
        already scored elsewhere this run -- a stale cache entry would
        otherwise silently return an empty log. Not on the hot path: only
        called for a handful of traced acts, not the full run batch.

        `off_credit` (see `_resolve_probability`) is appended AFTER `explain`,
        not alongside the other three ratios, so existing `cache.explain(...)[4]`
        callers (reaching for the explain list) keep working unchanged."""
        explain: list[str] = []
        off, sus, have = team_scores(team, opponent, self.cfg, explain=explain)
        lvl = self._blessing_level if blessing_level is None else blessing_level
        rl = self._reaction_levels if reaction_levels is None else reaction_levels
        off, sus = apply_blessing_state(team, off, sus, have, self.cfg, lvl, rl, explain=explain)
        p, stella, off_r, sus_r, off_credit = _resolve_probability(off, sus, opponent, self.cfg)
        return p, stella, off_r, sus_r, explain, off_credit
