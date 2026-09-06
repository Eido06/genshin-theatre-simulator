"""Vocabulary, validation, derivation and (de)serialisation for
data/characters.json.

Server-free, exactly like ui/season_schema.py: plain functions over plain
dicts, so the character editor's *rules* are testable without standing up an
HTTP server or a browser (test_anchors.py does exactly that).

Two rules this module exists to enforce, both the character-side mirror of the
season editor's "never reimplement engine math":

  1. **The derived numbers come from tools/, not from a second copy.** The five
     coarse fields go through tools.strength.derive and
     tools.build_roster.build_character; the offense/sustain decomposition is
     assembled from engine.py's own constants and helpers and then CHECKED
     against engine.char_offense/char_sustain, so a drift shows up as a loud
     mismatch in the UI rather than as a plausible-looking wrong number the
     user calibrates kit_quality against.

  2. **roster.json is written by the calculator and by nothing else.** save()
     writes characters.json, then re-reads it from disk and runs the real
     build_roster pipeline over it. The editor never constructs a roster entry
     itself, so there is no path by which a hand edit and a regeneration can
     disagree about what the simulator is reading.
"""

from __future__ import annotations

import json
from pathlib import Path

from engine import (CITLALI_REACTION_TAG, CRIT_VALUE_BASELINE, ER_FAIL_OFFENSE_MULT,
                    LUNAR_CHARGE_ENABLER_TAG, LUNAR_CHARGE_TAG, RARITY_OFFENSE_MULT,
                    ROLE_OFFENSE_WEIGHT, ROLE_SUSTAIN_WEIGHT, SELF_HEAL_TAG,
                    _constellation_multiplier, char_offense, char_sustain)
from models import ELEMENTS, ROLES, load_roster
from tools.archetypes import (ARCHETYPES, CHOOSABLE_SLOTS, ELEMENTAL_GOBLETS,
                              MAIN_STAT_MAX_5STAR, MAX_SUBSTAT_ROLL_5STAR, SLOTS)
from tools.build_roster import build, build_character, render as render_roster
from tools.build_roster import _to_json as roster_fields
from tools.character_model import (HEXEREI_CHARACTERS, KIT_UNLOCK_KEYS,
                                   SCHEMA_VERSION, WITCHS_REVELATION_CHARACTERS,
                                   OwnedCharacter, characters_json_text,
                                   default_go_key, load_characters)
from tools.import_good import EXPECTED_FORMAT, SUPPORTED_VERSIONS, _pieces_for
from tools.strength import (BUILD_RV_MAX, BUILD_RV_MIN, ER_NOT_SUPPLIED,
                            SET_QUALITY_OFF, derive)
from tools.validate_characters import (MAX_KIT_QUALITY, MAX_LEVEL, MAX_TALENT,
                                       MIN_KIT_QUALITY, MIN_LEVEL, MIN_TALENT,
                                       season_eligible,
                                       validate as validate_characters)
from ui.filesave import atomic_write, backup_file
from ui.season_schema import TAG_SEASON_REQUIREMENTS

CHARACTERS_PATH = "data/characters.json"
ROSTER_PATH = "data/roster.json"
SEASON_PATH = "data/season.json"

# ---------------------------------------------------------------------------
# Character tag catalogue
#
# Same job as season_schema.OPPONENT_TAGS, and for the same reason: a tag that
# is recorded but changes no simulated outcome must LOOK different from one
# that does, or the editor quietly invites the user to tune a knob that is not
# connected to anything. tools/validate_characters.py owns the authoritative
# live/inert split; this table adds the sentence explaining each one, and
# test_anchors.character_editor_tag_catalogue_ok checks the two agree in both
# directions so they cannot drift apart.
#
# kind: "live" (something reads it) | "inert" (recorded, unmodelled)
#     | "derived" (emitted by build_roster from kit_unlocks, not hand-set)
# ---------------------------------------------------------------------------
CHARACTER_TAGS: dict[str, dict] = {
    "ranged": {
        "kind": "live", "label": "Ranged",
        "desc": "Satisfies an `aerial` opponent's ranged check (MISSING_RANGED_PENALTY "
                "otherwise). On an `aerial_hydro` fight a HYDRO ranged character does "
                "NOT count -- a same-element hit does not react against a hydro-warded "
                "target."},
    "off_field": {
        "kind": "live", "label": "Off-field",
        "desc": "Damage/support happens while someone else is on-field."},
    "on_field": {
        "kind": "live", "label": "On-field",
        "desc": "Needs to hold the field to do their job."},
    "needs_healer": {
        "kind": "live", "label": "Needs a healer",
        "desc": "NEEDS_HEALER_PENALTY to offense unless the team has a healer or "
                "shielder (e.g. Skirk's Finale of the Deep). A soft penalty, not a gate."},
    LUNAR_CHARGE_TAG: {
        "kind": "live", "label": "Lunar-Charge converter",
        "desc": "Has the Moonsign Benediction passive, so hydro+electro can become "
                "Lunar-Charged rather than plain Electro-Charged. NOT enough alone: "
                "the promotion needs a second converter or an enabler on the same team."},
    LUNAR_CHARGE_ENABLER_TAG: {
        "kind": "live", "label": "Lunar-Charge enabler",
        "desc": "Feeds a converter's uptime with off-field hydro but cannot trigger "
                "the conversion alone."},
    SELF_HEAL_TAG: {
        "kind": "live", "label": "Self-sustaining",
        "desc": "Survives an `hp_drain` arcana alone (e.g. Arlecchino, who heals off "
                "her own HP-cost kit); everyone else on that team still takes "
                "HP_DRAIN_SELFHEAL_ONLY_PENALTY."},
    CITLALI_REACTION_TAG: {
        "kind": "live", "label": "Cryo RES shred",
        "desc": "Kit-native Hydro/Pyro RES shred on Frozen- or Melt-afflicted enemies. "
                "Fires when hydro+cryo or pyro+cryo are on the fielded team."},
    "hexerei": {
        "kind": "derived", "label": "Hexerei: Secret Rite",
        "desc": "Emitted into roster.json by build_roster whenever kit_unlocks.hexerei "
                "is ticked -- tick the unlock, do not hand-write the tag. The buff "
                "needs 2+ Hexerei characters on the same team to fire at all."},
    "aoe": {
        "kind": "inert", "label": "AoE",
        "desc": "Recorded but not modelled: nothing in engine.py or policies.py reads "
                "it, so it changes no simulated outcome."},
    "single_target": {
        "kind": "inert", "label": "Single target",
        "desc": "Recorded but not modelled -- changes no simulated outcome."},
    "battery": {
        "kind": "inert", "label": "Battery",
        "desc": "Recorded but not modelled -- energy generation has no engine model; "
                "the ER breakpoint (er_ok) is the only energy mechanic that exists."},
    "shield_breaker": {
        "kind": "inert", "label": "Shield breaker",
        "desc": "Recorded but not modelled -- changes no simulated outcome."},
}

KIT_UNLOCKS: dict[str, dict] = {
    "witchs_revelation": {
        "label": "Witch's Revelation",
        "desc": "v6.7 quest at Barbeloth, Lv70+. Always on once unlocked, and folds "
                "into kit_quality rather than being modelled separately -- raise "
                "kit_quality when you tick this. KNOWN GAP: Qiqi's is team-wide "
                "(+50% Superconduct/Stellar-Conduct DMG) and is recorded but not "
                "modelled.",
        "eligible": sorted(WITCHS_REVELATION_CHARACTERS)},
    "hexerei": {
        "label": "Hexerei: Secret Rite",
        "desc": "v6.2 'Witch's Homework' quest, Lv70+. Permanent per character, but "
                "the buff only fires with 2+ Hexerei characters on the same team, so "
                "it is a team-composition gate (engine.HEXEREI_TAG), not a flat "
                "multiplier. Ticking it emits the `hexerei` tag into roster.json.",
        "eligible": sorted(HEXEREI_CHARACTERS)},
}

# Main stats the game can actually roll in each slot. flower/plume are fixed,
# which is also why main_stat_weight averages over the other three only.
SLOT_MAIN_STATS: dict[str, list[str]] = {
    "flower": ["hp"],
    "plume": ["atk"],
    "sands": ["hp_", "atk_", "def_", "eleMas", "enerRech_"],
    "goblet": ["hp_", "atk_", "def_", "eleMas", *sorted(ELEMENTAL_GOBLETS),
               "physical_dmg_"],
    "circlet": ["hp_", "atk_", "def_", "eleMas", "critRate_", "critDMG_", "heal_"],
}


def vocab(known_sets: list[str] | None = None) -> dict:
    """Everything the front end needs to render a form without inventing its
    own copy of the rules."""
    return {
        "elements": sorted(ELEMENTS),
        "roles": sorted(ROLES),
        "rarities": sorted(RARITY_OFFENSE_MULT),
        "slots": list(SLOTS),
        "choosable_slots": list(CHOOSABLE_SLOTS),
        "slot_main_stats": SLOT_MAIN_STATS,
        "substats": sorted(MAX_SUBSTAT_ROLL_5STAR),
        "max_substat_roll": dict(MAX_SUBSTAT_ROLL_5STAR),
        "main_stat_max": dict(MAIN_STAT_MAX_5STAR),
        "tags": CHARACTER_TAGS,
        "kit_unlocks": KIT_UNLOCKS,
        "kit_unlock_keys": list(KIT_UNLOCK_KEYS),
        "archetypes": {k: {"key": a.key, "description": a.description,
                           "er_requirement": a.er_requirement,
                           "main_stats": a.main_stats,
                           "substat_weights": a.substat_weights}
                       for k, a in sorted(ARCHETYPES.items())},
        "known_sets": sorted(known_sets or []),
        "limits": {
            "level": [MIN_LEVEL, MAX_LEVEL],
            "talent": [MIN_TALENT, MAX_TALENT],
            "kit_quality": [MIN_KIT_QUALITY, MAX_KIT_QUALITY],
            "build_rv_clip": [BUILD_RV_MIN, BUILD_RV_MAX],
            "constellation": [0, 6],
            "er_not_supplied": ER_NOT_SUPPLIED,
        },
        "import_ownership": IMPORT_OWNERSHIP,
    }


# ---------------------------------------------------------------------------
# Load / normalise / serialise
# ---------------------------------------------------------------------------

def load_editable(path: str | Path = CHARACTERS_PATH) -> tuple[dict, list[str]]:
    """Read characters.json into the editor's document shape, plus notes about
    anything normalising it changed.

    The document is the file's own shape with each character round-tripped
    through OwnedCharacter, so the UI sees one canonical set of keys instead of
    "whatever this entry happened to spell out". Unknown and "_"-prefixed keys
    survive (OwnedCharacter.extra), so a hand-written comment explaining a
    kit_quality judgement is not deleted by the first save.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    version = raw.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ValueError(f"{path}: schema_version {version!r}, this editor speaks "
                         f"{SCHEMA_VERSION}. Migrate the file rather than opening it blind.")

    notes: list[str] = []
    chars, normalised = [], 0
    for entry in raw.get("characters", []):
        canonical = OwnedCharacter.from_json(entry).to_json()
        if canonical != entry:
            normalised += 1
        chars.append(canonical)
    if normalised:
        notes.append(f"{normalised} character(s) were missing optional keys or spelled "
                     f"them in a different order; they are shown -- and will be saved -- "
                     f"in the canonical form. A formatting change, not a semantic one.")
    order = [c["name"] for c in chars]
    if order != sorted(order):
        notes.append("Characters are saved in name order (they are not in the file "
                     "right now), so a re-import produces a reviewable diff rather "
                     "than a reshuffle.")

    doc = {"schema_version": SCHEMA_VERSION,
           "_comment": raw.get("_comment", ""),
           "characters": chars}
    return doc, notes


def characters_from_doc(doc: dict) -> list[OwnedCharacter]:
    return [OwnedCharacter.from_json(c) for c in doc.get("characters", [])]


def to_json_text(doc: dict) -> str:
    """One serialiser, shared with `python -m tools.import_good` -- see
    tools.character_model.characters_json_text."""
    return characters_json_text(characters_from_doc(doc), doc.get("_comment", ""))


def known_sets(doc: dict) -> list[str]:
    """Every artifact set already present in the file, so the detail view can
    offer a datalist instead of asking the user to remember GO's spelling."""
    out = set()
    for c in doc.get("characters", []):
        for p in c.get("artifacts") or []:
            if p.get("set"):
                out.add(p["set"])
        out.update(c.get("preferred_sets") or [])
    return sorted(out)


# ---------------------------------------------------------------------------
# Derivation: the five coarse fields, and the power decomposition behind them
# ---------------------------------------------------------------------------

def _offense_terms(ch) -> list[dict]:
    """char_offense as an ordered list of factors whose product is the value.

    Read off engine.py's own constants and helper (_constellation_multiplier),
    never re-derived -- and the caller checks the product against
    engine.char_offense, so if this list ever falls out of step with the
    function it decomposes, the UI says so instead of showing a wrong number
    that looks right."""
    crit_f = 1.0
    if ch.crit_value is not None and ch.role in ("dps", "subdps"):
        crit_f = ch.crit_value / CRIT_VALUE_BASELINE
    return [
        {"k": "role base", "v": 10.0 * ROLE_OFFENSE_WEIGHT[ch.role],
         "why": f"10 x ROLE_OFFENSE_WEIGHT[{ch.role}]"},
        {"k": "level", "v": ch.level / 90.0, "why": f"{ch.level}/90"},
        {"k": "talents", "v": (ch.talent_avg / 10.0) ** 1.5,
         "why": f"({ch.talent_avg:.1f}/10)^1.5 -- talents scale superlinearly"},
        {"k": "weapon", "v": ch.weapon_quality,
         "why": "weapon_quality, hand-maintained (GO's weapon data is placeholders)"},
        {"k": "artifacts", "v": ch.build_rv * ch.main_stat_weight * ch.set_quality,
         "why": f"build_rv {ch.build_rv} x main_stat_weight {ch.main_stat_weight} "
                f"x set_quality {ch.set_quality}"},
        {"k": "crit", "v": crit_f,
         "why": (f"crit_value {ch.crit_value} / baseline {CRIT_VALUE_BASELINE}"
                 if crit_f != 1.0 else
                 f"1.0 -- char_offense only reads crit_value for dps/subdps (role={ch.role})")},
        {"k": "constellation", "v": _constellation_multiplier(ch),
         "why": f"C{ch.constellation} on the {ch.rarity}-star table "
                f"({'CONS_BONUS_5STAR' if ch.rarity == 5 else 'CONS_BONUS_4STAR'})"},
        {"k": "rarity", "v": RARITY_OFFENSE_MULT.get(ch.rarity, 1.0),
         "why": f"RARITY_OFFENSE_MULT[{ch.rarity}] -- owns the ENTIRE 5-star-vs-4-star "
                f"gap; kit_quality must not re-encode it"},
        {"k": "kit_quality", "v": ch.kit_quality,
         "why": "within-rarity kit strength (1.0 = solid contemporary kit)"},
        {"k": "ER breakpoint", "v": 1.0 if ch.er_ok else ER_FAIL_OFFENSE_MULT,
         "why": ("er_ok -- rotation works" if ch.er_ok else
                 f"er_ok is FALSE: flat x{ER_FAIL_OFFENSE_MULT} (Invariant 7's "
                 f"breakpoint, not a slope)")},
    ]


def _sustain_terms(ch) -> list[dict]:
    return [
        {"k": "role base", "v": 4.0 * ROLE_SUSTAIN_WEIGHT[ch.role],
         "why": f"4 x ROLE_SUSTAIN_WEIGHT[{ch.role}]"},
        {"k": "level", "v": ch.level / 90.0, "why": f"{ch.level}/90"},
        {"k": "talents", "v": ch.talent_avg / 10.0,
         "why": f"{ch.talent_avg:.1f}/10 -- linear here, unlike offense"},
        {"k": "artifacts", "v": 0.5 + 0.5 * ch.build_rv,
         "why": f"0.5 + 0.5 x build_rv {ch.build_rv} -- sustain is less build-sensitive"},
        {"k": "kit_quality", "v": ch.kit_quality,
         "why": "applies to BOTH channels, unlike rarity/constellation (Invariant 9)"},
    ]


def _product(terms: list[dict]) -> float:
    out = 1.0
    for t in terms:
        out *= t["v"]
    return out


def derive_character(entry: dict, season, cfg=None) -> dict:
    """Everything the detail view shows for one character: the five coarse
    fields the simulator consumes, the step-by-step derivation behind them, and
    the offense/sustain decomposition they feed.

    Cheap enough to run on every keystroke -- no simulation, one pass over at
    most five artifacts -- which is the whole point of computing strength at
    edit time instead of during a batch.
    """
    c = OwnedCharacter.from_json(entry)
    strength_log: list[str] = []
    provenance: dict = {}
    built = build_character(c, season, prefer_unconverted=False,
                            explain=strength_log, provenance=provenance)

    detail = None
    raw_rv = None
    d = None
    if c.has_artifacts:
        d = derive(c)
        detail = {
            "total_cr": d.total_cr, "total_cd": d.total_cd, "total_er": d.total_er,
            "weighted_rv": d.weighted_rv, "n_pieces": d.n_pieces,
            "er_derivable": d.er_derivable,
            "set_quality_derivable": d.set_quality_derivable,
            "set_quality_ceiling": d.set_quality_ceiling,
            "declined": list(d.declined),
        }
        arch = ARCHETYPES[c.archetype]
        benchmark = (arch.benchmark_rv_excl_crit if d.crit_value is not None
                     else arch.benchmark_rv_incl_crit)
        raw_rv = round(d.weighted_rv / benchmark, 4) if benchmark else None
        detail["benchmark"] = benchmark
        detail["raw_build_rv"] = raw_rv

    off_terms = _offense_terms(built)
    sus_terms = _sustain_terms(built)
    offense, sustain = _product(off_terms), _product(sus_terms)
    # The check that keeps this decomposition honest. engine.char_offense
    # memoizes on id(), and `built` is freshly constructed here, so this is a
    # real evaluation rather than a cache echo.
    engine_off, engine_sus = char_offense(built), char_sustain(built)

    return {
        "name": c.name,
        "source": "artifacts" if c.has_artifacts else "unconverted",
        "roster_fields": roster_fields(built),
        "strength_explain": strength_log,
        "detail": detail,
        "offense": {"terms": off_terms, "total": offense, "engine": engine_off},
        "sustain": {"terms": sus_terms, "total": sustain, "engine": engine_sus},
        "matches_engine": (abs(offense - engine_off) < 1e-9
                           and abs(sustain - engine_sus) < 1e-9),
        "provenance": provenance,
        "flags": character_flags(c, built, raw_rv, d, provenance),
        "eligible": _is_eligible(c, season),
        "is_opening": built.is_opening,
        "is_special_guest": built.is_special_guest,
    }


def _is_eligible(c: OwnedCharacter, season) -> bool:
    return bool(c.owned and (c.element in set(season.elements)
                             or c.name in set(season.special_guests)))


def character_flags(c: OwnedCharacter, built, raw_rv: float | None,
                    d=None, provenance: dict | None = None) -> list[dict]:
    """Per-character things worth seeing at a glance in the overview table, in
    the same vocabulary the validation footer uses. Severity "bad" is never a
    save blocker here -- these are the user's own data judgements.

    `d` is the DerivedBuild and `provenance` the map build_roster filled in, so
    a DECLINED field is reported as declined -- what it fell back to and what it
    would have scored -- rather than the UI re-inferring that from an input's
    value and getting to a different answer than the pipeline did."""
    provenance = provenance or {}
    out: list[dict] = []
    if not built.er_ok:
        out.append({"level": "bad", "text":
                    f"er_ok FALSE -- offense is multiplied by {ER_FAIL_OFFENSE_MULT} flat"})
    er_src = provenance.get("er_ok")
    if er_src == "hand":
        out.append({"level": "warn", "text":
                    f"er_ok is NOT DERIVED -- nonartifact_er is still the "
                    f"{ER_NOT_SUPPLIED:.0%} default so the weapon's ER is missing, and "
                    f"the artifact-only total ({d.total_er if d else '?'}) sits under "
                    f"the {c.effective_er_requirement():.0%} requirement. Showing the "
                    f"`unconverted` hand value ({built.er_ok}). Fill in nonartifact_er "
                    f"to settle it"})
    elif er_src == "assumed":
        out.append({"level": "bad", "text":
                    f"er_ok is NOT DERIVED and there is no hand value either -- it is "
                    f"ASSUMED True, a free pass. Fill in nonartifact_er"})
    sq_src = provenance.get("set_quality")
    if sq_src in ("hand", "assumed"):
        ceiling = getattr(d, "set_quality_ceiling", None)
        out.append({"level": "warn" if sq_src == "hand" else "bad", "text":
                    f"set_quality is NOT DERIVED -- preferred_sets is empty, and the "
                    f"equipped pieces would score up to {ceiling} if named, so the "
                    f"{SET_QUALITY_OFF} floor would be a penalty for an unfilled field "
                    f"rather than a measurement. Showing the "
                    f"{'`unconverted` hand value' if sq_src == 'hand' else 'ASSUMED default'} "
                    f"({built.set_quality})"})
    n = len(c.artifacts or [])
    if c.has_artifacts and n < len(SLOTS):
        out.append({"level": "warn", "text":
                    f"only {n}/{len(SLOTS)} artifact slots filled -- build_rv and "
                    f"main_stat_weight are proportionally low by construction"})
    if not c.has_artifacts:
        out.append({"level": "info", "text":
                    "no artifact data; the `unconverted` hand values are passed through"})
    if raw_rv is not None and not (BUILD_RV_MIN <= raw_rv <= BUILD_RV_MAX):
        out.append({"level": "warn", "text":
                    f"raw build_rv {raw_rv} is outside the {BUILD_RV_MIN}-{BUILD_RV_MAX} "
                    f"clip, so it was clipped to {built.build_rv}. That usually means "
                    f"the archetype ({c.archetype}) is wrong, not that the artifacts "
                    f"are extraordinary"})
    if c.has_artifacts and not c.preferred_sets and provenance.get("set_quality") == "derived":
        out.append({"level": "info", "text":
                    f"no preferred_sets, but nothing equipped reaches 2 pieces of any "
                    f"one set -- so {SET_QUALITY_OFF} is a real off-set measurement, "
                    f"not a missing-input default"})
    if c.talent_avg_override is not None and any(v > 0 for v in c.talents.values()):
        out.append({"level": "warn", "text":
                    f"talent_avg_override ({c.talent_avg_override}) is set AND real "
                    f"talent levels are entered -- the override WINS, so the entered "
                    f"levels do nothing. It is a migration artifact from the old "
                    f"fractional talent_avg; clear it to let the real levels apply"})
    if c.has_artifacts and not c.archetype_reviewed:
        out.append({"level": "warn", "text":
                    f"archetype {c.archetype!r} is still a seed from role, but real "
                    f"artifacts are present and every derived number depends on it"})
    return out


def overview(doc: dict, season) -> list[dict]:
    """One row per character for the roster table. Runs the real calculator for
    every character, which is why it is a request rather than something the
    front end assembles."""
    rows = []
    for entry in doc.get("characters", []):
        c = OwnedCharacter.from_json(entry)
        provenance: dict = {}
        built = build_character(c, season, prefer_unconverted=False,
                                provenance=provenance)
        raw_rv = None
        d = None
        if c.has_artifacts:
            d = derive(c)
            arch = ARCHETYPES[c.archetype]
            bm = (arch.benchmark_rv_excl_crit if d.crit_value is not None
                  else arch.benchmark_rv_incl_crit)
            raw_rv = round(d.weighted_rv / bm, 4) if bm else None
        rows.append({
            "name": c.name, "element": c.element, "rarity": c.rarity,
            "role": c.role, "archetype": c.archetype,
            "level": c.level, "constellation": c.constellation,
            "owned": c.owned, "eligible": _is_eligible(c, season),
            "is_opening": built.is_opening,
            "is_special_guest": built.is_special_guest,
            "is_trial": c.is_trial, "is_support_cast": c.is_support_cast,
            "n_pieces": len(c.artifacts or []),
            "source": "artifacts" if c.has_artifacts else "unconverted",
            "kit_quality": c.kit_quality,
            "weapon_quality": c.weapon.quality,
            "talent_avg": round(c.talent_avg, 2),
            "build_rv": built.build_rv, "raw_build_rv": raw_rv,
            "main_stat_weight": built.main_stat_weight,
            "set_quality": built.set_quality,
            "crit_value": built.crit_value, "er_ok": built.er_ok,
            "tags": list(built.tags),
            "offense": round(char_offense(built), 3),
            "sustain": round(char_sustain(built), 3),
            "provenance": provenance,
            "flags": character_flags(c, built, raw_rv, d, provenance),
        })
    return rows


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate(doc: dict, season=None) -> dict:
    """tools/validate_characters.py plus the checks that only make sense with a
    season in hand and a human in front of the screen.

    Errors block a save (a file the build refuses to read is worse than an
    unsaved edit); warnings never do -- this is the user's own account data and
    they are entitled to a roster the tool finds odd.
    """
    chars = characters_from_doc(doc)
    rep = validate_characters(chars, season)
    errors = list(rep.errors)
    warnings = list(rep.warnings)
    if season is not None:
        warnings.extend(season_fit_warnings(chars, season))
    return {"errors": errors, "warnings": warnings}


def season_fit_warnings(chars: list[OwnedCharacter], season) -> list[str]:
    """Things that are legitimate to have on an account but pointless for THIS
    season -- roster size, element coverage, tags gone inert, opening cast the
    user does not own."""
    out: list[str] = []
    elems = set(season.elements)
    eligible = season_eligible(chars, season)
    by_name = {c.name: c for c in chars}

    n = len(eligible)
    if n < season.min_cast:
        out.append(f"{n} season-eligible characters, below min_cast {season.min_cast}. "
                   f"The season is not playable this short, and roster size feeds "
                   f"Blessing Level's static component -- the gap is zero or negative "
                   f"here (Invariant 5).")
    elif n > season.max_cast:
        out.append(f"{n} season-eligible characters, above max_cast {season.max_cast}. "
                   f"build_roster refuses to write a roster this large; mark the "
                   f"surplus owned=false.")

    for e in sorted(elems):
        have = [c.name for c in eligible if c.element == e]
        if not have:
            out.append(f"No eligible {e} character at all, and {e} is one of this "
                       f"season's three elements -- every reaction pairing it is out "
                       f"of reach.")
        elif len(have) < 4:
            out.append(f"Only {len(have)} eligible {e} character(s) ({', '.join(sorted(have))}); "
                       f"{e} cannot fill a team on its own and vigor on those bodies "
                       f"will be scarce.")

    for name in season.opening_characters:
        c = by_name.get(name)
        if c is None:
            continue                    # validate_characters already errors on this
        if not c.owned:
            out.append(f"Opening Character {name} is marked owned=false. The game gives "
                       f"a TRIAL version with a fixed build -- set is_trial and enter "
                       f"that build, rather than leaving your own investment numbers on "
                       f"a character you do not have.")
        elif c.is_trial:
            out.append(f"Opening Character {name} is flagged is_trial, so the numbers "
                       f"here should be the trial build's, not an owned one's.")

    owned_eligible = {c.name for c in eligible}
    for tag, needed, why in TAG_SEASON_REQUIREMENTS:
        holders = sorted(c.name for c in eligible if tag in c.tags)
        if holders and not needed <= elems:
            out.append(f"Tag '{tag}' is inert this season: {', '.join(holders)} carry it, "
                       f"but the season lacks {'/'.join(sorted(needed - elems))} and {why}.")
    for c in chars:
        inert = sorted(t for t in c.tags if CHARACTER_TAGS.get(t, {}).get("kind") == "inert")
        if inert and c.name in owned_eligible:
            out.append(f"{c.name}: tag(s) {', '.join(inert)} are recorded but not modelled "
                       f"anywhere -- they change no simulated outcome.")
        if "hexerei" in c.tags and not c.kit_unlocks.get("hexerei"):
            out.append(f"{c.name}: `hexerei` is hand-written into tags while "
                       f"kit_unlocks.hexerei is false. build_roster passes the tag "
                       f"straight through, so the team gate would fire on an account "
                       f"that has not done the quest. Tick the unlock or drop the tag.")

    if not any(c.role == "healer" for c in eligible):
        needy = sorted(c.name for c in eligible if "needs_healer" in c.tags)
        out.append("No eligible character has role=='healer' this season."
                   + (f" {', '.join(needy)} carry `needs_healer`, so NEEDS_HEALER_PENALTY "
                      f"applies on every team they are fielded in."
                      if needy else
                      " Survival-objective acts and the hp_drain arcana lean hard on one."))

    lunar_conv = [c.name for c in eligible if LUNAR_CHARGE_TAG in c.tags]
    lunar_en = [c.name for c in eligible if LUNAR_CHARGE_ENABLER_TAG in c.tags]
    if {"hydro", "electro"} <= elems and not (len(lunar_conv) >= 2
                                              or (lunar_conv and lunar_en)):
        out.append(f"Lunar-Charged cannot be activated by the eligible roster: it needs "
                   f"2 converters, or 1 converter plus an enabler (there are "
                   f"{len(lunar_conv)} converter(s), {len(lunar_en)} enabler(s)). Any act "
                   f"tagged wants_lunar_charged takes HARD_GATE_PENALTY.")
    return out


# ---------------------------------------------------------------------------
# Genshin Optimizer import: an explicit ownership table, then a diff
# ---------------------------------------------------------------------------

# WHO OWNS WHAT, and why. This is the whole merge design in one table; the UI
# renders it verbatim next to the diff so the rule is visible at the moment it
# matters rather than buried in a docstring.
#
# `default_on` is the part that took a decision. Task I's brief lists level,
# constellation, talents and weapon as GO-owned -- but task G established
# against this account's real export that GO's character block is bulk-defaulted
# (48 of 51 characters on starter white weapons, talents uniformly 9/9/9, levels
# uniformly 90, constellations uniformly 0, against a hand roster with Diona 60,
# Xingqiu C6, Fischl C6), so importing it would overwrite good hand data with
# placeholders. The resolution is not to hide those fields but to offer them
# per character, defaulted OFF, with the reason attached: the export stays
# representable, and a re-import cannot silently flatten hand-entered
# investment. Flip them on for a character whose GO entry you know is real.
IMPORT_OWNERSHIP = [
    {"group": "artifacts", "owner": "go", "default_on": True,
     "fields": ["artifacts"],
     "why": "Real account state: 434 varied pieces with genuine main stats and "
            "substats. The one thing GO exports that is worth importing."},
    {"group": "level", "owner": "go-suspect", "default_on": False,
     "fields": ["level"],
     "why": "GO's export has every character at level 90; the hand roster has "
            "Diona 60, Neuvillette 70, Xingqiu 80. Off unless you know this "
            "character's GO entry is real."},
    {"group": "constellation", "owner": "go-suspect", "default_on": False,
     "fields": ["constellation"],
     "why": "GO's export has everyone at C0; the hand roster has Xingqiu C6, "
            "Fischl C6, Arlecchino C2."},
    {"group": "talents", "owner": "go-suspect", "default_on": False,
     "fields": ["talents"],
     "why": "GO's export is uniformly 9/9/9. Importing also clears "
            "talent_avg_override, which is the only place a migrated "
            "fractional talent_avg survives."},
    {"group": "weapon", "owner": "go-suspect", "default_on": False,
     "fields": ["weapon"],
     "why": "48 of 51 characters hold starter white weapons in the export. "
            "weapon_quality in particular is a hand-calibrated 0.4-1.0 scale "
            "GO has no equivalent of, and is never overwritten -- only name, "
            "refinement and level are."},
    {"group": "user", "owner": "user", "default_on": False, "editable": False,
     "fields": ["kit_quality", "archetype", "archetype_reviewed", "role",
                "preferred_sets", "er_requirement", "nonartifact_crit",
                "nonartifact_er", "kit_unlocks", "tags", "buff_elements",
                "owned", "is_trial", "is_support_cast", "unconverted",
                "element", "rarity", "weapon.quality"],
     "why": "Judgement calls and account facts GO knows nothing about. NEVER "
            "touched by an import, at any setting."},
]

_GO_GROUPS = [g["group"] for g in IMPORT_OWNERSHIP if g["owner"] != "user"]
_DEFAULT_GROUPS = [g["group"] for g in IMPORT_OWNERSHIP if g.get("default_on")]


def read_export(text_or_path: str) -> dict:
    """Accept either a pasted GOOD document or a path to one."""
    text = text_or_path.strip()
    if not text.startswith("{"):
        text = Path(text).read_text(encoding="utf-8")
    export = json.loads(text)
    fmt, version = export.get("format"), export.get("version")
    if fmt != EXPECTED_FORMAT:
        raise ValueError(f"format {fmt!r}, expected {EXPECTED_FORMAT!r}. This is not a "
                         f"Genshin Optimizer GOOD export.")
    if version not in SUPPORTED_VERSIONS:
        raise ValueError(f"GOOD version {version!r}; the importer was written against "
                         f"{SUPPORTED_VERSIONS}. Inspect the file before trusting a "
                         f"blind import.")
    return export


def _artifact_change(existing: list[dict] | None, incoming) -> dict | None:
    before = existing or []
    after = [p.to_json() for p in sorted(incoming, key=lambda p: SLOTS.index(p.slot))]
    if before == after:
        return None
    return {"group": "artifacts", "field": "artifacts",
            "before": _artifact_summary(before), "after": _artifact_summary(after),
            "value": after}


def _artifact_summary(pieces: list[dict]) -> str:
    if not pieces:
        return "(none)"
    return ", ".join(f"{p['slot']}: {p['set']}+{p['level']} {p['main']}"
                     for p in sorted(pieces, key=lambda p: SLOTS.index(p["slot"])))


def plan_import(doc: dict, export: dict) -> dict:
    """What a re-import WOULD change, per character and per field group.

    Nothing is applied here. The UI shows this, the user ticks groups, and
    apply_import recomputes the same plan server-side and applies only the
    ticked groups -- so what gets written is always a fresh read of the export,
    never a value that made a round trip through the browser.
    """
    pieces = _pieces_for(export)
    export_chars = {c["key"]: c for c in export.get("characters", [])}
    rows, unmatched = [], []

    for entry in doc.get("characters", []):
        key = entry.get("go_key") or default_go_key(entry["name"])
        if key not in export_chars:
            unmatched.append({"name": entry["name"], "go_key": key,
                              "why": "not in the export at all -- keeps everything it has"})
            continue
        gc = export_chars[key]
        changes = []
        got = pieces.get(key)
        if got:
            ch = _artifact_change(entry.get("artifacts"), got)
            if ch:
                changes.append(ch)
        elif entry.get("artifacts"):
            changes.append({"group": "artifacts", "field": "artifacts",
                            "before": _artifact_summary(entry["artifacts"]),
                            "after": "(nothing equipped in the export)", "value": None,
                            "note": "the export shows this character with no equipped "
                                    "artifacts; importing would CLEAR the ones on file"})

        for field, group, incoming in (
                ("level", "level", int(gc.get("level", 0)) or None),
                ("constellation", "constellation", gc.get("constellation")),
        ):
            if incoming is None:
                continue
            if entry.get(field) != incoming:
                changes.append({"group": group, "field": field,
                                "before": entry.get(field), "after": incoming,
                                "value": incoming})
        talents = _go_talents(gc)
        if talents and entry.get("talents") != talents:
            changes.append({"group": "talents", "field": "talents",
                            "before": _fmt_talents(entry.get("talents")),
                            "after": _fmt_talents(talents), "value": talents})
        weapon = _go_weapon(export, key)
        if weapon:
            cur = entry.get("weapon") or {}
            if any(cur.get(k) != v for k, v in weapon.items()):
                changes.append({"group": "weapon", "field": "weapon",
                                "before": f"{cur.get('name') or '(unset)'} "
                                          f"R{cur.get('refinement')} Lv{cur.get('level')}",
                                "after": f"{weapon['name']} R{weapon['refinement']} "
                                         f"Lv{weapon['level']}",
                                "value": weapon,
                                "note": "weapon_quality is never imported -- it is a "
                                        "hand-calibrated scale GO has no equivalent of"})
        if changes:
            rows.append({"name": entry["name"], "go_key": key, "changes": changes})

    known = {(c.get("go_key") or default_go_key(c["name"])) for c in doc.get("characters", [])}
    return {
        "rows": sorted(rows, key=lambda r: r["name"]),
        "unmatched": sorted(unmatched, key=lambda r: r["name"]),
        "in_export_only": sorted(set(export_chars) - known),
        "default_groups": list(_DEFAULT_GROUPS),
        "groups": list(_GO_GROUPS),
        "ownership": IMPORT_OWNERSHIP,
    }


def _go_talents(gc: dict) -> dict | None:
    t = gc.get("talent") or {}
    got = {k: t.get(k) for k in ("auto", "skill", "burst")}
    if any(v is None for v in got.values()):
        return None
    return {k: int(v) for k, v in got.items()}


def _fmt_talents(t) -> str:
    if not t:
        return "(unset)"
    return "/".join(str(t.get(k, "?")) for k in ("auto", "skill", "burst"))


def _go_weapon(export: dict, key: str) -> dict | None:
    for w in export.get("weapons", []):
        if w.get("location") == key:
            return {"name": w.get("key", ""), "refinement": int(w.get("refinement", 1)),
                    "level": int(w.get("level", 1))}
    return None


def apply_import(doc: dict, export: dict, accept: dict) -> tuple[dict, list[str]]:
    """`accept` is {character name: [group, ...]}. Returns the new document and
    a per-character log of what was applied.

    User-owned fields are not merely left alone by accident here -- there is no
    branch that writes one. weapon_quality survives because the weapon group
    updates name/refinement/level in place rather than replacing the object.
    """
    plan = plan_import(doc, export)
    by_name = {r["name"]: r for r in plan["rows"]}
    out = {**doc, "characters": [dict(c) for c in doc.get("characters", [])]}
    log: list[str] = []

    for entry in out["characters"]:
        row = by_name.get(entry["name"])
        if not row:
            continue
        groups = set(accept.get(entry["name"]) or [])
        applied = []
        for change in row["changes"]:
            if change["group"] not in groups:
                continue
            field, value = change["field"], change["value"]
            if field == "weapon":
                weapon = dict(entry.get("weapon") or {})
                weapon.update(value)      # quality deliberately untouched
                entry["weapon"] = weapon
            elif field == "talents":
                entry["talents"] = value
                # A real talent triple supersedes the migration's fractional
                # average; leaving both would silently keep using the old one.
                entry["talent_avg_override"] = None
            else:
                entry[field] = value
            applied.append(field)
        if applied:
            log.append(f"{entry['name']}: {', '.join(applied)}")
    return out, log


# ---------------------------------------------------------------------------
# Saving: characters.json, then the calculator, then roster.json
# ---------------------------------------------------------------------------

def _roster_index(text: str) -> dict[str, dict]:
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return {c["name"]: c for c in raw.get("characters", [])}


# The fields the simulator actually consumes. A change to one of these is what
# "the roster moved" means; anything else is bookkeeping.
_WATCHED = ("build_rv", "main_stat_weight", "set_quality", "crit_value", "er_ok",
            "kit_quality", "weapon_quality", "level", "talent_avg", "constellation",
            "tags", "is_opening", "is_special_guest", "role", "element", "rarity")

_ROSTER_DEFAULTS = {"build_rv": 0.7, "main_stat_weight": 1.0, "set_quality": 1.0,
                    "crit_value": None, "er_ok": True, "kit_quality": 1.0,
                    "weapon_quality": 0.7, "level": 90, "talent_avg": 9.0,
                    "constellation": 0, "tags": [], "is_opening": False,
                    "is_special_guest": False, "role": "dps", "element": "hydro",
                    "rarity": 5}


def roster_diff(before_text: str, after_text: str) -> dict:
    """Which characters' derived fields moved, and by how much.

    A silent regeneration of the file the simulator depends on is exactly the
    thing that produces an unexplained clear-rate shift three sessions later,
    so every save says what it did to roster.json -- including "nothing".
    """
    before, after = _roster_index(before_text), _roster_index(after_text)
    changed, added, removed = [], sorted(set(after) - set(before)), sorted(set(before) - set(after))
    for name in sorted(set(before) & set(after)):
        b, a = before[name], after[name]
        fields = []
        for f in _WATCHED:
            bv = b.get(f, _ROSTER_DEFAULTS[f])
            av = a.get(f, _ROSTER_DEFAULTS[f])
            if bv == av:
                continue
            delta = None
            if isinstance(bv, (int, float)) and isinstance(av, (int, float)) \
                    and not isinstance(bv, bool) and not isinstance(av, bool):
                delta = round(av - bv, 4)
            fields.append({"field": f, "before": bv, "after": av, "delta": delta})
        if fields:
            changed.append({"name": name, "fields": fields})
    return {"changed": changed, "added": added, "removed": removed,
            "n_before": len(before), "n_after": len(after)}


def save(doc: dict, characters_path: str | Path = CHARACTERS_PATH,
         roster_path: str | Path = ROSTER_PATH,
         season_path: str | Path = SEASON_PATH,
         backup_dir: str | Path | None = None) -> dict:
    """Write characters.json, then regenerate roster.json from it.

    In this order, and never in the other one: the calculator reads the file
    back off disk, so what lands in roster.json is provably derived from what
    landed in characters.json rather than from the editor's in-memory document.
    Both files are backed up before either is written, and both writes are
    atomic -- an interrupted save leaves the old pair intact and consistent.
    """
    characters_path, roster_path = Path(characters_path), Path(roster_path)
    text = to_json_text(doc)
    json.loads(text)                       # never write anything unparseable

    before_roster = (roster_path.read_text(encoding="utf-8")
                     if roster_path.exists() else "")

    backups = {"characters": backup_file(characters_path, backup_dir),
               "roster": backup_file(roster_path, backup_dir)}
    char_bytes = atomic_write(characters_path, text)
    load_characters(characters_path)       # prove the loader can read it back

    built, eligible = build(str(characters_path), str(season_path), verbose=False)
    roster_text = render_roster(built)
    roster_bytes = atomic_write(roster_path, roster_text)
    load_roster(roster_path)               # prove the simulator can read it

    return {
        "characters": {"path": str(characters_path), "bytes": char_bytes,
                       "backup": backups["characters"], "count": len(doc["characters"])},
        "roster": {"path": str(roster_path), "bytes": roster_bytes,
                   "backup": backups["roster"], "count": len(built),
                   "identical": roster_text == before_roster},
        "n_derived": sum(1 for c in eligible if c.has_artifacts),
        "diff": roster_diff(before_roster, roster_text),
    }
