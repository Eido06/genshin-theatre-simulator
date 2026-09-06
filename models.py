"""Core data structures for the Imaginarium Theatre simulator.

Design notes:
- Characters carry investment/build info; derived power is computed in engine.py
  so tuning constants live in one place.
- Everything is plain dataclasses + JSON-loadable so the season/roster files
  stay hand-editable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------------------
# Characters
# ---------------------------------------------------------------------------

ROLES = {"dps", "subdps", "support", "healer", "shielder"}
ELEMENTS = {"pyro", "hydro", "electro", "cryo", "dendro", "anemo", "geo"}


@dataclass
class Character:
    name: str
    element: str
    role: str                       # primary role, one of ROLES
    rarity: int = 5                 # 4 or 5

    # --- investment ---
    level: int = 90
    talent_avg: float = 8.0         # average of the three talent levels
    constellation: int = 0
    weapon_quality: float = 0.7     # 0..1  (0.4 ~ lvl90 3*, 0.7 ~ good 4*, 1.0 ~ signature 5*)

    # --- artifacts (per earlier design discussion) ---
    build_rv: float = 0.7           # actual_RV / archetype_benchmark, clipped 0.3..1.3
    main_stat_weight: float = 1.0   # avg over sands/goblet/circlet: 1.0 optimal, 0.7 ok, 0.3 off
    set_quality: float = 1.0        # 1.0 correct 4pc, 0.85 correct 2+2, 0.7 off-set
    crit_value: float | None = None # optional: 1 + min(CR,1)*CD, overrides part of build_rv for dps
    er_ok: bool = True              # meets its ER breakpoint

    # --- kit quality ---
    # How strong this character's KIT is *within its own rarity tier*, as a
    # multiplier on both offense and sustain. 1.0 = a solid contemporary kit
    # for its rarity; see docs/strength_model.md for the full anchored scale.
    #
    # Deliberately NOT a rarity signal: RARITY_OFFENSE_MULT in engine.py owns
    # the entire 5-star-vs-4-star gap (Invariant 9), so a top-tier 4-star and a
    # top-tier 5-star both sit near 1.25 here and the 0.80 multiplier remains
    # the only thing separating them. Encoding "5-stars hit harder" here too
    # would count rarity twice.
    #
    # Per-character build data, like weapon_quality -- not a balance constant,
    # so Invariant 2 does not apply. Maintained in data/characters.json and
    # written through to data/roster.json by tools/build_roster.py.
    kit_quality: float = 1.0        # ESTIMATE, hand-assigned per character

    # --- tags for matchup logic ---
    tags: list[str] = field(default_factory=list)
    # actually read by engine.py/policies.py: "ranged", "off_field",
    #             "on_field", "needs_healer", "lunar_charge" (has the
    #             Moonsign Benediction passive and can actually trigger
    #             Lunar-Charged, e.g. Flins, Ineffa), "lunar_charge_enabler"
    #             (feeds a converter's uptime via off-field Hydro but can't
    #             trigger it alone, e.g. Aino), "self_heal" (sustains
    #             themself without a dedicated healer, e.g. Arlecchino),
    #             "cryo_res_shred" (Citlali's kit-native Hydro/Pyro RES
    #             shred on Frozen/Melt-afflicted enemies), "hexerei"
    #             (Hexerei: Secret Rite -- fires only with 2+ tagged members
    #             on the fielded team; emitted by tools/build_roster.py ONLY
    #             when kit_unlocks.hexerei is true in data/characters.json)
    # inert (no logic reads them yet -- see CLAUDE.md "Known open
    # questions"): "aoe", "single_target", "battery", "shield_breaker"

    # supports whose kit specifically buffs only these elements (e.g.
    # Chevreuse: pyro/electro RES shred + ATK%, gated on the team staying
    # inside them). Empty = a generic/universal support like Kazuha.
    buff_elements: list[str] = field(default_factory=list)

    # --- theatre-specific flags ---
    is_opening: bool = False        # one of the 6 Opening Characters (gets blessing)
    is_trial: bool = False          # trial copy (fixed decent build)
    is_support_cast: bool = False   # borrowed friend unit (excluded from vigor restores)
    is_special_guest: bool = False  # off-element guest (buffs on them count double)

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"{self.name}: unknown role {self.role!r}")
        if self.element not in ELEMENTS:
            raise ValueError(f"{self.name}: unknown element {self.element!r}")


# ---------------------------------------------------------------------------
# Acts / season
# ---------------------------------------------------------------------------

@dataclass
class Opponent:
    """One concrete enemy configuration an act's pool can offer.

    `weight` is the RNG weight when a pool has more entries than get
    presented at once; it's meaningless for a single-entry pool.
    """
    name: str
    enemy_level: int
    total_hp: float                 # summed nominal HP of the wave(s), in millions
    enemy_count: int = 1
    objective: str = "dps"          # "dps" | "survival" | "escort"
    # matchup tags the scorer understands, e.g.:
    #   "wants_electro_charged", "wants_freeze", "aerial", "shielded_pyro",
    #   "heavy_pressure", "grouped", "single_target"
    tags: list[str] = field(default_factory=list)
    weight: float = 1.0


@dataclass
class Act:
    index: int                      # 1..10
    name: str
    is_boss: bool = False
    opponents: list[Opponent] = field(default_factory=list)


@dataclass
class ArcanaChallenge:
    """Optional bonus fight: unlocked after a specific act, stays
    attemptable through the end of the season. Consumes vigor like any
    normal fight (win or lose) and competes with the main 10 acts for that
    same scarce pool -- not a free retry-forever capability check."""
    name: str
    enemy_level: int
    total_hp: float
    unlock_after_act: int   # first act index after which this can be attempted
    enemy_count: int = 1
    objective: str = "survival"
    tags: list[str] = field(default_factory=list)


@dataclass
class Season:
    name: str
    elements: list[str]             # the 3 allowed elements
    opening_characters: list[str]   # 6 names; must exist in roster
    special_guests: list[str]       # names; off-element allowed
    min_cast: int = 28
    max_cast: int = 32
    acts: list[Act] = field(default_factory=list)
    arcana: list[ArcanaChallenge] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Between-act economy: Fantasia Flowers, event cards, mystery caches.
#
# "Battle cards" (choosing which enemy in an act's pool to fight) are NOT
# modelled here -- that's already the Opponent pool + OpponentPolicy machinery
# elsewhere in the codebase. This section is the *shop* phase between acts.
# ---------------------------------------------------------------------------

@dataclass
class BoonOption:
    """One offered Wondrous Boon card. Round 4 (R8): confirmed by the user --
    every Wondrous Boon in the real game is a specific reaction upgrade; there
    is no generic-buff boon variant. A card names one reaction (can be a dead
    draw if the player doesn't want that reaction)."""
    label: str
    reaction_pair: frozenset[str]
    reaction_level_after: int


@dataclass
class EventSlot:
    """One card in the between-act shop panel."""
    kind: str            # "recruit_broad" | "recruit_elemental" | "boon" | "mystery_free" | "mystery_rare"
    cost: int
    recruit_options: tuple[Character, ...] = ()  # populated for recruit_* kinds
    boon_options: tuple[BoonOption, ...] = ()    # populated for "boon"


@dataclass
class EconomyState:
    """Run-scoped economy state, threaded through simulate_run and mutated
    by the shop phase each act."""
    flowers: int
    rerolls: int
    blessing_level: int = 0
    reaction_levels: dict[frozenset[str], int] = field(default_factory=dict)
    bonus_offers: int = 0    # from a Mystery Cache "offer_boost" outcome; consumed by the next slot drawn


@dataclass
class EconomyEvent:
    """One resolved shop-panel slot, for logging."""
    kind: str                  # "buy" | "skip" | "reroll" | "mystery_free" | "mystery_rare"
    slot_kind: str | None = None
    detail: str = ""
    cost: int = 0


@dataclass
class MysteryOutcome:
    """One possible resolved effect of a Mystery Cache (free or rare).

    Round 4 (R3): the user supplied the real event list from the wiki.
    Confirmed real categories this sim models: bonus Fantasia Flowers, Vigor
    restore, extra rerolls, more offer options next event ("A Thousand
    Wonders"/"A Thousand Mysteries"/"Prearranged Program"), and a flat
    Blessing Level point ("Powerful Blessing" -- previously an unconfirmed
    extrapolation in this codebase, now directly confirmed). `lose_flowers`
    and `recruit_lockout` were REMOVED after that list showed no standalone
    "lose all your Flowers" outcome anywhere, and the only recruit-lockout-
    shaped effect in the real game ("Consecutive Countermeasures") is a
    compound card -- a free Wondrous Boon THAT ALSO locks out recruiting --
    not a pure negative draw with no offsetting benefit. `free_recruit` is
    kept as a coarse approximation despite the same caveat (every real
    recruit-granting event costs something -- all current Flowers, or a
    lockout) -- narrowing that is future work, not done here; see CLAUDE.md's
    "Known open questions" for the full real event list this was checked
    against, which is considerably richer than this table (per-event-type
    cost discounts, cast recycling, compound bundled effects) and not fully
    modeled.
    """
    kind: str   # "flowers" | "vigor_restore" | "reroll" | "offer_boost" | "blessing_point" |
                # "free_recruit"
    weight: float = 1.0
    amount: float = 0.0


def _default_mystery_outcomes() -> list[MysteryOutcome]:
    return [
        MysteryOutcome(kind="flowers", weight=0.36, amount=30),
        MysteryOutcome(kind="vigor_restore", weight=0.22, amount=1),
        MysteryOutcome(kind="free_recruit", weight=0.17, amount=1),
        MysteryOutcome(kind="blessing_point", weight=0.16, amount=1),
        MysteryOutcome(kind="offer_boost", weight=0.09, amount=1),
        MysteryOutcome(kind="reroll", weight=0.05, amount=1),
    ]


def _default_rare_mystery_outcomes() -> list[MysteryOutcome]:
    # paid, so a noticeably better risk/reward ratio: bigger positives
    return [
        MysteryOutcome(kind="flowers", weight=0.30, amount=70),
        MysteryOutcome(kind="free_recruit", weight=0.23, amount=1),
        MysteryOutcome(kind="vigor_restore", weight=0.20, amount=2),
        MysteryOutcome(kind="blessing_point", weight=0.18, amount=2),
        MysteryOutcome(kind="reroll", weight=0.14, amount=1),
        MysteryOutcome(kind="offer_boost", weight=0.07, amount=2),
    ]


@dataclass
class EconomyConfig:
    """Fantasia Flower economy tuning. Values marked ESTIMATE in the inline
    comments are not sourced from any confirmed patch note -- calibrate
    after eyeballing sim behaviour, same spirit as season.json's hand-tuned
    enemy stats."""
    start_flowers: int = 100
    # ESTIMATE, calibrated so the shop phase can actually sustain the
    # vigor math: 10 acts x 4 slots = 40 vigor-uses needed against 6
    # openers x 2 vigor = 12 starting, so roughly 14+ more bodies need
    # recruiting across 9 shop phases, with real slack for imperfect play.
    flowers_per_act_clear: int = 130         # ESTIMATE
    # CONFIRMED (round 3, P9): the real mechanic is a panel of 4 cards drawn
    # at once; the player picks at most one, and picking ANY card (including
    # the free Mystery Cache) redraws a fresh panel of 4. This is the panel
    # SIZE now, not a count of purchases per break -- a break can span many
    # panels (see economy.run_shop_phase's draw -> pick -> refresh loop).
    event_slots_per_break: int = 4

    cost_recruit_broad: int = 60
    cost_recruit_elemental: int = 60         
    cost_boon: int = 60
    cost_rare_mystery: int = 40              # free Mystery Cache costs 0

    start_rerolls: int = 2                   # run-wide, not per-act
    rerolls_per_rare_cache: int = 1          # the only source of extra rerolls

    reaction_max_level: int = 4
    # Blessing Level has a static account-level component (extra owned
    # characters above the season's roster minimum -- this is the same
    # thing the old blessing_flat_per_extra/blessing_extras mechanic
    # modelled, just expressed through blessing_level now) and a dynamic
    # per-run component that grows as boons get bought. Recruiting a
    # character INTO this run's active team doesn't move either number --
    # it doesn't change how many characters the account owns.
    blessing_per_extra_roster_slot: int = 2  # per account character above season.min_cast
    blessing_per_boon: int = 1               # Blessing Level gained per boon (generic or reaction)

    companion_broad_offer_count: int = 3
    companion_elemental_offer_count: int = 2
    boon_offer_count: int = 3

    event_type_weights: dict[str, float] = field(default_factory=lambda: {   # ESTIMATE
        "recruit_broad": 0.40, "recruit_elemental": 0.20, "boon": 0.25,
        "mystery_free": 0.10, "mystery_rare": 0.05,
    })
    mystery_outcomes: list[MysteryOutcome] = field(default_factory=_default_mystery_outcomes)
    rare_mystery_outcomes: list[MysteryOutcome] = field(default_factory=_default_rare_mystery_outcomes)


# ---------------------------------------------------------------------------
# Simulation config (all tunables in one place)
# ---------------------------------------------------------------------------

@dataclass
class SimConfig:
    n_runs: int = 10_000
    base_seed: int = 1234           # CRN: run i uses seed base_seed + i for BOTH arms

    # fight resolution
    logistic_k: float = 7.0         # steepness; higher = more deterministic
    stella_ratio: float = 1.8       # offense ratio needed for "stella expected"

    # difficulty derivation
    reference_level: int = 90       # our characters' assumed level for def calc
    survival_scale: float = 1.0     # global multiplier on survival requirements

    # scoring
    resonance_bonus: float = 0.10
    reaction_fit_bonus: float = 0.15
    anti_synergy_penalty: float = 0.20   # two on-field dps
    blessing_power_per_level: float = 0.0075  # power per Blessing Level point
    opening_blessing_bonus: float = 0.10    # buff on opening characters

    # failure model (vertical slice: immediate death => both 0)
    max_restarts: int = 2    # per-fight re-attempts (restart battle event)
    max_rewinds: int = 0     # checkpoint rewinds (not yet implemented)

    # a separate knob from max_restarts, per the same "keep retry budgets
    # distinct" principle as the rewind/restart split above -- this governs
    # how many times a not-yet-cleared Arcana Challenge may be re-attempted
    # at a *later* act-break (each a fresh vigor cost, confirmed by the
    # user), not the instant same-attempt reroll max_restarts already
    # covers within a single fielding decision.
    arcana_max_restarts: int = 2

    # recruitment
    offers_per_event: int = 2       # random candidates offered after each act

    # opponent pool
    opponent_choices: int = 2       # candidates drawn from an act's pool per attempt

    # between-act economy
    economy: EconomyConfig = field(default_factory=EconomyConfig)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _strip_comments(raw: dict) -> dict:
    """Drop keys starting with "_" so a hand-edited data file can carry inline
    notes. Every loader below feeds its dict straight into a dataclass
    constructor, which would otherwise reject an unknown key -- so without this,
    a JSON file literally cannot explain itself. Added when
    data/reference_season.json needed to say, in the file, that it must not be
    edited to track the live season (CLAUDE.md Invariant 6)."""
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def load_roster(path: str | Path) -> list[Character]:
    """Accepts either shape:
      - a bare JSON list of characters (data/roster.json, the original format)
      - {"_comment": ..., "characters": [...]} (data/reference_roster.json)
    A bare list has nowhere to hang a comment key, which is the only reason the
    wrapped form exists."""
    raw = json.loads(Path(path).read_text())
    entries = raw["characters"] if isinstance(raw, dict) else raw
    return [Character(**_strip_comments(c)) for c in entries]


_FLAT_OPPONENT_FIELDS = {"enemy_level", "total_hp", "enemy_count", "objective", "tags"}


def _parse_act(raw: dict) -> Act:
    raw = _strip_comments(raw)
    if "opponents" in raw:
        opponents = [Opponent(**_strip_comments(o)) for o in raw.pop("opponents")]
    else:
        # backward-compat: flat single-enemy act, wrapped as a 1-entry pool.
        opp_fields = {k: raw.pop(k) for k in list(raw) if k in _FLAT_OPPONENT_FIELDS}
        opponents = [Opponent(name=raw["name"], weight=1.0, **opp_fields)]
    return Act(opponents=opponents, **raw)


def season_from_dict(raw: dict) -> Season:
    """Parse an already-loaded season mapping. Split out of load_season so the
    season editor can build a Season from its in-memory document (to preview an
    unsaved change) without round-tripping through a temp file -- and, more to
    the point, without a second copy of this parsing that could drift."""
    raw = _strip_comments(raw)
    raw["acts"] = [_parse_act(a) for a in raw.get("acts", [])]
    raw["arcana"] = [ArcanaChallenge(**_strip_comments(a)) for a in raw.get("arcana", [])]
    return Season(**raw)


def load_season(path: str | Path) -> Season:
    return season_from_dict(json.loads(Path(path).read_text()))