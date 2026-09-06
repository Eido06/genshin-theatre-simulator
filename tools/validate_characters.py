"""Loud, specific validation of data/characters.json.

Runs before build_roster writes anything. The point is that a typo in a
hand-edited data file should stop the pipeline with a sentence naming the
character and the field, not silently produce a roster that quietly scores
wrong for the rest of the season.

Errors block the build. Warnings print and continue -- reserved for things that
are suspicious but legitimately might be intended.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from models import ELEMENTS, ROLES
from engine import (CITLALI_REACTION_TAG, LUNAR_CHARGE_ENABLER_TAG,
                    LUNAR_CHARGE_TAG, SELF_HEAL_TAG)
from tools.archetypes import ARCHETYPES, SLOTS
from tools.character_model import (HEXEREI_CHARACTERS, KIT_UNLOCK_KEYS,
                                   OwnedCharacter, WITCHS_REVELATION_CHARACTERS)
from tools.strength import compute_set_quality

# Every character tag any part of the codebase reads, plus the ones documented
# as deliberately inert. Kept here (not imported wholesale) so that adding a tag
# to a data file without teaching anything to read it fails loudly.
LIVE_TAGS = {
    "ranged", "off_field", "on_field", "needs_healer",
    LUNAR_CHARGE_TAG, LUNAR_CHARGE_ENABLER_TAG, SELF_HEAL_TAG,
    CITLALI_REACTION_TAG,
    "hexerei",   # Task G: gated on kit_unlocks.hexerei, read by engine.team_scores
}
INERT_TAGS = {"aoe", "single_target", "battery", "shield_breaker"}
KNOWN_TAGS = LIVE_TAGS | INERT_TAGS

MIN_KIT_QUALITY, MAX_KIT_QUALITY = 0.5, 1.5
MIN_TALENT, MAX_TALENT = 1, 15
MIN_LEVEL, MAX_LEVEL = 1, 90
CRIT_ROLES = ("dps", "subdps")


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def render(self) -> str:
        lines = []
        for w in self.warnings:
            lines.append(f"  WARN  {w}")
        for e in self.errors:
            lines.append(f"  ERROR {e}")
        return "\n".join(lines)


def validate(chars: list[OwnedCharacter], season=None) -> ValidationReport:
    rep = ValidationReport()
    err, warn = rep.errors.append, rep.warnings.append

    seen: dict[str, int] = {}
    for c in chars:
        seen[c.name] = seen.get(c.name, 0) + 1
    for name, n in sorted(seen.items()):
        if n > 1:
            err(f"{name}: appears {n} times; names are the join key to season.json "
                f"and to the GO export, so they must be unique")

    for c in chars:
        if c.element not in ELEMENTS:
            err(f"{c.name}: unknown element {c.element!r} (known: {sorted(ELEMENTS)})")
        if c.role not in ROLES:
            err(f"{c.name}: unknown role {c.role!r} (known: {sorted(ROLES)})")
        if c.archetype not in ARCHETYPES:
            err(f"{c.name}: unknown archetype {c.archetype!r} "
                f"(known: {sorted(ARCHETYPES)})")
        if c.rarity not in (4, 5):
            err(f"{c.name}: rarity {c.rarity!r}; engine.RARITY_OFFENSE_MULT only "
                f"knows 4 and 5")

        for t in c.tags:
            if t not in KNOWN_TAGS:
                err(f"{c.name}: unknown tag {t!r}. Add it to LIVE_TAGS here AND "
                    f"teach engine.py/policies.py to read it, or drop it")
        for e in c.buff_elements:
            if e not in ELEMENTS:
                err(f"{c.name}: buff_elements has unknown element {e!r}")

        if not (MIN_LEVEL <= c.level <= MAX_LEVEL):
            err(f"{c.name}: level {c.level} outside {MIN_LEVEL}-{MAX_LEVEL}")
        if not (0 <= c.constellation <= 6):
            err(f"{c.name}: constellation {c.constellation} outside 0-6")
        for k, v in sorted(c.talents.items()):
            # 0 is the migration sentinel for "real levels unknown, see
            # talent_avg_override" -- allowed only while that override is set.
            if v == 0 and c.talent_avg_override is not None:
                continue
            if not (MIN_TALENT <= v <= MAX_TALENT):
                err(f"{c.name}: talent {k}={v} outside {MIN_TALENT}-{MAX_TALENT}")
        if c.talent_avg_override is not None and not (0 < c.talent_avg_override <= MAX_TALENT):
            err(f"{c.name}: talent_avg_override {c.talent_avg_override} outside "
                f"0-{MAX_TALENT}")
        # The override's EXIT PATH. It is a migration bridge for the fractional
        # talent_avg values (9.5, 6.7) the hand-written roster.json held, which
        # no triple of integers reproduces -- and it WINS over `talents`, so
        # without this warning a user who later fills in real talent levels
        # would see them have no effect at all, silently and forever.
        if c.talent_avg_override is not None and any(v > 0 for v in c.talents.values()):
            real = "/".join(str(c.talents.get(k, 0)) for k in ("auto", "skill", "burst"))
            warn(f"{c.name}: talent_avg_override {c.talent_avg_override} is set AND "
                 f"real talent levels are entered ({real}, average "
                 f"{sum(c.talents.values()) / len(c.talents):.2f}). The override "
                 f"wins, so the entered levels are being IGNORED. It is a migration "
                 f"artifact -- clear it (set talent_avg_override to null) to let the "
                 f"real levels take effect")

        if not (MIN_KIT_QUALITY <= c.kit_quality <= MAX_KIT_QUALITY):
            err(f"{c.name}: kit_quality {c.kit_quality} outside "
                f"{MIN_KIT_QUALITY}-{MAX_KIT_QUALITY}. It is a within-rarity kit "
                f"multiplier, not a rarity signal -- see docs/strength_model.md")

        if not c.owned and c.artifacts:
            err(f"{c.name}: marked owned=false but carries {len(c.artifacts)} "
                f"artifacts. An unowned character cannot have gear equipped; "
                f"either flip owned, or clear the artifacts")

        for k in c.kit_unlocks:
            if k not in KIT_UNLOCK_KEYS:
                err(f"{c.name}: unknown kit_unlock {k!r} (known: {list(KIT_UNLOCK_KEYS)})")
        if c.kit_unlocks.get("hexerei") and c.name not in HEXEREI_CHARACTERS:
            err(f"{c.name}: kit_unlocks.hexerei is true, but they are not a Hexerei "
                f"character. Known Hexerei: {sorted(HEXEREI_CHARACTERS)}")
        if c.kit_unlocks.get("witchs_revelation") and c.name not in WITCHS_REVELATION_CHARACTERS:
            err(f"{c.name}: kit_unlocks.witchs_revelation is true, but they have no "
                f"Witch's Revelation. Known: {sorted(WITCHS_REVELATION_CHARACTERS)}")
        if (c.kit_unlocks.get("witchs_revelation") or c.kit_unlocks.get("hexerei")) \
                and c.level < 70:
            err(f"{c.name}: a kit unlock is ticked but level is {c.level}; both "
                f"unlock quests require Lv70+")

        if c.artifacts:
            by_slot: dict[str, int] = {}
            for p in c.artifacts:
                if p.slot not in SLOTS:
                    err(f"{c.name}: artifact slot {p.slot!r} (known: {list(SLOTS)})")
                by_slot[p.slot] = by_slot.get(p.slot, 0) + 1
            for slot, n in sorted(by_slot.items()):
                if n > 1:
                    err(f"{c.name}: {n} pieces in the {slot} slot; only one can be equipped")
            if len(c.artifacts) < len(SLOTS):
                warn(f"{c.name}: only {len(c.artifacts)}/{len(SLOTS)} artifact slots "
                     f"filled -- derived build_rv/main_stat_weight will be "
                     f"proportionally low, which is intended, not a bug")
            if not c.preferred_sets:
                _, derivable, ceiling = compute_set_quality(c)
                if derivable:
                    warn(f"{c.name}: no preferred_sets, but nothing equipped reaches "
                         f"2 pieces of any one set, so set_quality is a real "
                         f"off-set measurement rather than a missing-input default")
                else:
                    warn(f"{c.name}: has artifacts but no preferred_sets, so "
                         f"set_quality DECLINES to derive and the `unconverted` hand "
                         f"value is carried instead. Naming the right set(s) would "
                         f"score up to {ceiling}")
            if not c.archetype_reviewed:
                warn(f"{c.name}: archetype {c.archetype!r} is still a seed from role "
                     f"(archetype_reviewed=false), but real artifacts are present -- "
                     f"the derived numbers depend on it")

        if c.unconverted and not c.artifacts:
            cv = c.unconverted.get("crit_value")
            if cv is not None and c.role not in CRIT_ROLES:
                warn(f"{c.name}: unconverted crit_value={cv} but role={c.role}; "
                     f"engine.char_offense only reads crit_value for {CRIT_ROLES}, "
                     f"so this value is inert")

    owned = [c for c in chars if c.owned]
    if not any(c.role == "healer" for c in owned):
        needy = [c.name for c in owned if "needs_healer" in c.tags]
        if needy:
            err(f"{needy} carry `needs_healer` but the owned roster has no "
                f"role=='healer' character at all -- NEEDS_HEALER_PENALTY would "
                f"apply on every single team they are fielded in")

    if season is not None:
        eligible = season_eligible(owned, season)
        by_name = {c.name for c in eligible}
        for name in season.opening_characters:
            if name not in by_name:
                err(f"season opening character {name!r} is not in the eligible "
                    f"roster (owned, and either a season element or a special "
                    f"guest). The run starts with them, so the season cannot be "
                    f"simulated without them")
        for name in season.special_guests:
            if name not in {c.name for c in owned}:
                err(f"season special guest {name!r} is not owned")
        if len(eligible) > season.max_cast:
            err(f"{len(eligible)} characters are season-eligible but max_cast is "
                f"{season.max_cast}. Mark the surplus owned=false, or raise "
                f"max_cast: {sorted(c.name for c in eligible)}")
        if len(eligible) < season.min_cast:
            warn(f"only {len(eligible)} season-eligible characters against "
                 f"min_cast {season.min_cast}; Blessing Level's static component "
                 f"is computed from the gap and will be zero or negative")

    return rep


def season_eligible(chars: list[OwnedCharacter], season) -> list[OwnedCharacter]:
    """The season filter, shared with build_roster: a character is eligible if
    their element is one of the season's three, or they are a named special
    guest (guests are off-element by definition)."""
    elements = set(season.elements)
    guests = set(season.special_guests)
    return [c for c in chars
            if c.owned and (c.element in elements or c.name in guests)]
