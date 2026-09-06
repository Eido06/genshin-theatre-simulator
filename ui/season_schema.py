"""Vocabulary, validation and (de)serialisation for data/season.json.

Deliberately server-free: everything here is a plain function over plain
dicts, so the season editor's *rules* are testable without standing up an
HTTP server or a browser (test_anchors.py does exactly that).

The one rule this module exists to enforce: **it never reimplements engine
math.** Difficulty derivation goes through engine.act_requirements and the
roster preview goes through ScoreCache/TeamPolicy.rank, because a second copy
of either would drift from the simulator within a session or two and the user
would be calibrating against a number the simulator never uses.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from engine import (ACTIVATION_GATE_TAGS, ALL_HARD_GATE_TAGS, CITLALI_REACTION_TAG,
                    HARD_GATE_TAGS, LUNAR_CHARGE_ENABLER_TAG, LUNAR_CHARGE_TAG,
                    ScoreCache, act_requirements, reaction_display_name,
                    season_reaction_pairs)
from models import (ELEMENTS, Act, ArcanaChallenge, Opponent, Season, SimConfig,
                    load_season)
from ui.filesave import BACKUP_DIRNAME, atomic_write, backup_file

SEASON_PATH = "data/season.json"
ROSTER_PATH = "data/roster.json"
# BACKUP_DIRNAME comes in from ui.filesave and is deliberately re-exported here
# for callers that already read it off this module: backups live in a folder
# beside the file being edited, so it is a folder NAME, not a path.
_ = BACKUP_DIRNAME

N_ACTS = 10
N_OPENING = 6
OBJECTIVES = ("dps", "survival", "escort")

# Character tags whose effect depends on the season's ELEMENTS, and what they
# need to be live at all. Shared with ui/character_schema.py, which asks the
# same question of data/characters.json that this module asks of the built
# roster -- one table, so the two editors cannot come to different conclusions
# about whether a tag is doing anything this season.
TAG_SEASON_REQUIREMENTS = (
    (CITLALI_REACTION_TAG, {"cryo"},
     "its Hydro/Pyro RES shred is gated on a Freeze or Melt pair being present"),
    (LUNAR_CHARGE_TAG, {"hydro", "electro"},
     "Lunar-Charged is the hydro+electro reaction"),
    (LUNAR_CHARGE_ENABLER_TAG, {"hydro", "electro"},
     "it only feeds a Lunar-Charged converter's uptime"),
)

# ---------------------------------------------------------------------------
# Opponent tag catalogue
#
# Every tag the editor is willing to write into season.json, with what reads
# it. The "inert" class is as much the point of this table as the live ones:
# CLAUDE.md's open questions list single_target as recorded-but-unmodelled, and
# an editor that offered it beside the live tags with no visual difference
# would quietly invite the user to calibrate a boss with a knob that does
# nothing. test_anchors.season_editor_tag_catalogue_ok checks each claim here
# against the engine's actual behaviour, so this table cannot drift silently.
#
# kind: "difficulty" (feeds act_requirements) | "soft" (bonus on an otherwise
# normal fight) | "hard" (HARD_GATE_PENALTY if unsatisfied) | "matchup" | "inert"
# ---------------------------------------------------------------------------
OPPONENT_TAGS: dict[str, dict] = {
    "grouped": {
        "kind": "difficulty", "label": "Grouped",
        "desc": "Enemies clump, so the per-extra-enemy spread penalty in "
                "act_requirements is halved. Makes the fight EASIER."},
    "heavy_pressure": {
        "kind": "difficulty", "label": "Heavy pressure",
        "desc": "Multiplies the survival requirement (HEAVY_PRESSURE_MULT). Harder "
                "on the sustain axis only; offense requirement is untouched."},
    "wants_freeze": {
        "kind": "soft", "label": "Freeze helps",
        "desc": "Soft bonus (reaction_fit_bonus) when hydro+cryo are both on the "
                "fielded team. Not a requirement."},
    "wants_electro_charged": {
        "kind": "soft", "label": "Electro-Charged helps",
        "desc": "Soft bonus (reaction_fit_bonus) when hydro+electro are both on the "
                "fielded team. Not a requirement."},
    "requires_freeze": {
        "kind": "hard", "label": "Freeze REQUIRED",
        "desc": "HARD_GATE_PENALTY (x0.3 offense) unless hydro+cryo are present. "
                "Satisfied by element presence alone."},
    "requires_overload": {
        "kind": "hard", "label": "Overload REQUIRED",
        "desc": "HARD_GATE_PENALTY (x0.3 offense) unless pyro+electro are present. "
                "Satisfied by element presence alone."},
    "wants_lunar_charged": {
        "kind": "hard", "label": "Lunar-Charged REQUIRED",
        "desc": "HARD_GATE_PENALTY (x0.3 offense) unless Lunar-Charged is actually "
                "ACTIVE: a lunar_charge converter backed by an enabler or a second "
                "converter. Hydro+electro presence alone does NOT satisfy this."},
    "aerial": {
        "kind": "matchup", "label": "Aerial",
        "desc": "MISSING_RANGED_PENALTY unless someone on the team carries the "
                "'ranged' tag."},
    "aerial_hydro": {
        "kind": "matchup", "label": "Aerial, Hydro-warded",
        "desc": "Narrows 'aerial': hydro ranged members stop satisfying it, and a "
                "pyro/cryo/electro member earns HYDRO_WARD_BREAK_BONUS. Pair it with "
                "'aerial' -- alone it grants the bonus but never runs the ranged check."},
    "shielded_pyro": {
        "kind": "matchup", "label": "Pyro shields",
        "desc": "PYRO_SHIELD_HYDRO_BONUS when any hydro element is on the team."},
    "hp_drain": {
        "kind": "matchup", "label": "Continuous HP drain",
        "desc": "Needs a real healer (shielders do NOT count) or a 'self_heal' dps, "
                "or sustain is crushed by HP_DRAIN_NO_SUSTAIN_MULT. Used by Lunar "
                "Arcanum I."},
    "single_target": {
        "kind": "inert", "label": "Single target",
        "desc": "RECORDED BUT NOT MODELLED. Nothing in engine.py or policies.py reads "
                "this tag -- see CLAUDE.md's open question about wiring up the "
                "aoe/single_target pair. Setting it changes no simulated outcome."},
}
KNOWN_OPPONENT_TAGS = frozenset(OPPONENT_TAGS)

# The two-level reaction control. A row exists for every reaction the ENGINE has
# a tag for -- not just the season's own three pairings -- because a hard gate
# can legitimately name an off-season reaction that only a special guest can
# produce (this season's Hiljetta requires_overload works solely because pyro
# guests Arlecchino/Chevreuse exist). `soft`/`hard` of None means the engine has
# no tag for that half, and the editor greys that half out with `*_note` as the
# reason, rather than offering a control that silently writes nothing.
REACTION_ROWS: tuple[dict, ...] = (
    {"key": "freeze", "label": "Freeze", "pair": ("hydro", "cryo"),
     "soft": "wants_freeze", "hard": "requires_freeze",
     "soft_note": "", "hard_note": ""},
    {"key": "electro_charged", "label": "Electro-Charged", "pair": ("hydro", "electro"),
     "soft": "wants_electro_charged", "hard": None,
     "soft_note": "",
     "hard_note": "No hard gate for plain Electro-Charged. If the fight really needs "
                  "the ATK-scaling version, use the Lunar-Charged row -- they are "
                  "different reactions in this model."},
    {"key": "lunar_charged", "label": "Lunar-Charged", "pair": ("hydro", "electro"),
     "soft": None, "hard": "wants_lunar_charged",
     "soft_note": "No soft form; wants_lunar_charged is all-or-nothing.",
     "hard_note": "Checks the reaction is ACTIVE (converter + enabler or 2nd "
                  "converter), not merely that hydro+electro are present."},
    {"key": "overload", "label": "Overloaded", "pair": ("pyro", "electro"),
     "soft": None, "hard": "requires_overload",
     "soft_note": "No soft form -- the engine has no wants_overload tag.",
     "hard_note": ""},
)

_TAGGED_PAIRS = {frozenset(r["pair"]) for r in REACTION_ROWS}


def reaction_rows(elements: list[str], roster=None) -> list[dict]:
    """REACTION_ROWS annotated for one season: can these elements produce the
    reaction at all, and can the roster actually field it? Those two answers
    differ on purpose -- special guests are off-element by design.

    Season reaction pairs with no engine tag at all are appended as DISABLED
    rows rather than omitted, because that is a real known gap (CLAUDE.md: "an
    explicit 'wants Stellar-Conduct' soft tag ... the general question remains
    open") and a season built around one of them should say so out loud.
    """
    season_elems = set(elements)
    roster_elems = {c.element for c in roster} if roster else set()
    rows = []
    for row in REACTION_ROWS:
        pair = set(row["pair"])
        rows.append({**row,
                     "in_season_elements": pair <= season_elems,
                     "roster_can_field": (pair <= roster_elems) if roster else None,
                     "available": True})
    if len(season_elems) == 3:
        stub = Season(name="", elements=list(elements), opening_characters=[],
                      special_guests=[])
        for pair in season_reaction_pairs(stub):
            if pair in _TAGGED_PAIRS:
                continue
            rows.append({
                "key": "_".join(sorted(pair)), "label": reaction_display_name(pair),
                "pair": tuple(sorted(pair)), "soft": None, "hard": None,
                "soft_note": "", "hard_note": "",
                "in_season_elements": True,
                "roster_can_field": (pair <= roster_elems) if roster else None,
                "available": False,
                "unavailable_note": (
                    f"This is one of the season's three Brilliant Blessing reactions, "
                    f"but engine.py has no opponent tag for it -- neither a soft want "
                    f"nor a hard gate. An act cannot ask for "
                    f"{reaction_display_name(pair)} until one is added to team_scores. "
                    f"Known gap; see CLAUDE.md's open questions."),
            })
    return rows


# ---------------------------------------------------------------------------
# Load / normalise / serialise
# ---------------------------------------------------------------------------

_OPPONENT_FLAT_FIELDS = ("enemy_level", "total_hp", "enemy_count", "objective", "tags")

_SEASON_KEY_ORDER = ("name", "elements", "opening_characters", "special_guests",
                     "min_cast", "max_cast", "acts", "arcana")
_ACT_KEY_ORDER = ("index", "name", "is_boss", "opponents")
_OPPONENT_KEY_ORDER = ("name", "enemy_level", "total_hp", "enemy_count",
                       "objective", "tags", "weight")
_ARCANA_KEY_ORDER = ("name", "enemy_level", "total_hp", "enemy_count",
                     "unlock_after_act", "objective", "tags")

# Keys dropped on write when they equal the loader's default -- exactly what
# tools/build_roster.py does for roster.json. The file stays as terse as the
# hand-written one, and the output is canonical no matter what the input
# happened to spell out. models.py applies the same defaults on load, so this
# is a formatting choice and never a semantic one.
#
# Read off the dataclasses rather than hand-listed, because a hand-listed table
# gets this exactly one kind of wrong: dropping a field that has no default is
# not terseness, it writes a file load_season cannot read. Season.special_guests
# is precisely that field (required, and empty in plenty of real seasons), and a
# hand-written table had it wrong until season_editor_roundtrip_ok caught it.
def _droppable_defaults(cls) -> dict:
    out = {}
    for f in dataclasses.fields(cls):
        if f.default is not dataclasses.MISSING:
            out[f.name] = f.default
        elif f.default_factory is not dataclasses.MISSING:   # type: ignore[misc]
            out[f.name] = f.default_factory()                # type: ignore[misc]
    return out


_ACT_DEFAULTS = _droppable_defaults(Act)
_OPPONENT_DEFAULTS = _droppable_defaults(Opponent)
_ARCANA_DEFAULTS = _droppable_defaults(ArcanaChallenge)
_SEASON_DEFAULTS = _droppable_defaults(Season)


def load_editable(path: str | Path = SEASON_PATH) -> tuple[dict, list[str]]:
    """Read season.json into the editor's document shape, plus notes about
    anything normalising it changed. Unknown and "_"-prefixed keys are carried
    through untouched, so a hand-written comment key survives a save."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    notes: list[str] = []
    acts = []
    for act in raw.get("acts", []):
        act = dict(act)
        if "opponents" not in act:
            # models._parse_act still accepts this old flat single-enemy form.
            # The editor normalises it to the equivalent 1-entry pool so the UI
            # has one shape to render; saving writes the pool form back, which
            # load_season parses identically. A formatting change, not a
            # semantic one -- but the user is told it happened.
            flat = {k: act.pop(k) for k in _OPPONENT_FLAT_FIELDS if k in act}
            act["opponents"] = [{"name": act.get("name", ""), **flat}]
            notes.append(f"Act {act.get('index', '?')} used the old flat single-enemy "
                         f"form; it is shown -- and will be saved -- as the equivalent "
                         f"1-entry opponent pool.")
        act["opponents"] = [dict(o) for o in act["opponents"]]
        acts.append(act)
    doc = dict(raw)
    doc["acts"] = acts
    doc["arcana"] = [dict(a) for a in raw.get("arcana", [])]
    return doc, notes


def _emit(d: dict, order: tuple[str, ...], defaults: dict) -> dict:
    """Known keys in canonical order, dropping defaults; then everything else
    (unknown keys, "_comment") in its original order, so nothing is lost."""
    out = {}
    for k in order:
        if k not in d:
            continue
        v = d[k]
        if k in defaults and v == defaults[k]:
            continue
        out[k] = v
    for k, v in d.items():
        if k not in order:
            out[k] = v
    return out


def _inline(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))


def to_json_text(doc: dict) -> str:
    """Canonical season.json text for an editor document.

    Hand-rolled rather than json.dumps(indent=2) to preserve the layout the
    hand-written file already uses: one line per opponent, one line per arcana,
    inline element/name arrays. Plain indent=2 expands every 3-element list onto
    5 lines and grows this file by ~40%, which matters because a human reads and
    hand-edits it -- and a one-line-per-opponent file also produces a diff that
    names the opponent that changed.
    """
    season = _emit(dict(doc), _SEASON_KEY_ORDER, _SEASON_DEFAULTS)
    lines = ["{"]
    items = list(season.items())
    for i, (key, value) in enumerate(items):
        tail = "," if i < len(items) - 1 else ""
        if key == "acts":
            lines.append('  "acts": [')
            acts = [_emit(dict(a), _ACT_KEY_ORDER, _ACT_DEFAULTS) for a in value]
            for j, act in enumerate(acts):
                act_tail = "," if j < len(acts) - 1 else ""
                head = ", ".join(f"{_inline(k)}: {_inline(v)}"
                                 for k, v in act.items() if k != "opponents")
                opps = [_emit(o, _OPPONENT_KEY_ORDER, _OPPONENT_DEFAULTS)
                        for o in act.get("opponents", [])]
                if not opps:
                    lines.append(f'    {{{head}, "opponents": []}}{act_tail}')
                    continue
                lines.append(f'    {{{head}, "opponents": [')
                for m, opp in enumerate(opps):
                    lines.append(f"      {_inline(opp)}"
                                 + ("," if m < len(opps) - 1 else ""))
                lines.append(f"    ]}}{act_tail}")
            lines.append("  ]" + tail)
        elif key == "arcana":
            arcs = [_emit(dict(a), _ARCANA_KEY_ORDER, _ARCANA_DEFAULTS) for a in value]
            if not arcs:
                lines.append(f'  "arcana": []{tail}')
                continue
            lines.append('  "arcana": [')
            for j, arc in enumerate(arcs):
                lines.append(f"    {_inline(arc)}" + ("," if j < len(arcs) - 1 else ""))
            lines.append("  ]" + tail)
        else:
            lines.append(f"  {_inline(key)}: {_inline(value)}{tail}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def opponent_from_dict(d: dict) -> Opponent:
    """Editor row -> Opponent, with the coercion a browser form needs (every
    field arrives as a string). Raises ValueError naming the offending field."""
    def num(key, cast, default):
        v = d.get(key, default)
        if v in (None, ""):
            return default
        try:
            return cast(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key}: {v!r} is not a number") from None
    return Opponent(
        name=str(d.get("name", "") or ""),
        enemy_level=num("enemy_level", int, 90),
        total_hp=num("total_hp", float, 0.0),
        enemy_count=num("enemy_count", int, 1),
        objective=str(d.get("objective") or "dps"),
        tags=list(d.get("tags") or []),
        weight=num("weight", float, 1.0),
    )


# ---------------------------------------------------------------------------
# Derived difficulty and roster preview -- both delegate to engine code
# ---------------------------------------------------------------------------

def derive_requirements(opponent: dict | Opponent, cfg: SimConfig | None = None) -> dict:
    """The offense/survival requirement pair the SIMULATOR will use for this
    opponent. Straight through to engine.act_requirements: deliberately no
    arithmetic of its own, per Invariant 3 and this editor's rule that it must
    never hold a second copy of the difficulty math."""
    opp = opponent if isinstance(opponent, Opponent) else opponent_from_dict(opponent)
    offense_req, survival_req = act_requirements(opp, cfg or SimConfig())
    return {"offense_req": offense_req, "survival_req": survival_req}


def static_blessing_level(roster, season: Season, cfg: SimConfig) -> int:
    """The Blessing Level a run STARTS at, from account roster size alone --
    the same expression simulate.simulate_run uses, so the preview's baseline
    is the real one rather than a guess."""
    return cfg.economy.blessing_per_extra_roster_slot * max(0, len(roster) - season.min_cast)


def preview_against_roster(opponent: dict | Opponent, roster, season: Season,
                           cfg: SimConfig | None = None, n_teams: int = 3,
                           blessing_level: int | None = None) -> dict:
    """What the best fieldable team would actually do against this opponent.

    Everyone is fieldable and no boons have been bought, so this is the roster's
    BEST CASE -- an upper bound, not a run outcome. That is the useful shape for
    calibration: if the best possible team cannot beat an act, no run will.

    A fresh ScoreCache per call is deliberate. ScoreCache._base keys on
    id(opponent), and the Opponent here is built per request and then garbage
    collected, so a long-lived cache could hand back another opponent's score
    for a recycled id.
    """
    opp = opponent if isinstance(opponent, Opponent) else opponent_from_dict(opponent)
    cfg = cfg or SimConfig()
    from policies import GreedyTeamPolicy    # local: keeps this cost off the menu

    cache = ScoreCache(season, cfg)
    lvl = static_blessing_level(roster, season, cfg) if blessing_level is None else blessing_level
    cache.set_blessing_state(lvl, {})
    ranked = GreedyTeamPolicy().rank(list(roster), opp, cache)
    if not ranked:
        return {"error": "no team could be formed from the roster"}
    teams = []
    for p, team in ranked[:n_teams]:
        _p, stella, off_ratio, sus_ratio, off_credit = cache.evaluate(team, opp)
        teams.append({"p": p, "stella": stella, "off_ratio": off_ratio,
                      "sus_ratio": sus_ratio, "off_credit": off_credit,
                      "members": [c.name for c in team]})
    return {"blessing_level": lvl, "n_searched": len(ranked), "teams": teams}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def validate(doc: dict, roster=None) -> dict:
    """Return {"errors": [...], "warnings": [...]}. Errors block a save;
    warnings never do -- the user maintains this file by hand and knows things
    the validator does not (a roster rebuild that has not happened yet, say)."""
    errors: list[str] = []
    warnings: list[str] = []

    if not str(doc.get("name", "")).strip():
        errors.append("Season name is empty.")

    elements = list(doc.get("elements") or [])
    if len(elements) != 3:
        errors.append(f"A season has exactly 3 elements; this one has {len(elements)}.")
    for e in elements:
        if e not in ELEMENTS:
            errors.append(f"Unknown element {e!r} (known: {', '.join(sorted(ELEMENTS))}).")
    if len(set(elements)) != len(elements):
        errors.append("The season's elements must be distinct.")

    opening = list(doc.get("opening_characters") or [])
    if len(opening) != N_OPENING:
        errors.append(f"A season designates exactly {N_OPENING} Opening Characters; "
                      f"this one lists {len(opening)}.")
    if len(set(opening)) != len(opening):
        errors.append("An Opening Character is listed twice.")

    min_cast, max_cast = _num(doc.get("min_cast", 28)), _num(doc.get("max_cast", 32))
    if min_cast is None or max_cast is None:
        errors.append("min_cast/max_cast must be numbers.")
    elif min_cast > max_cast:
        errors.append(f"min_cast ({min_cast:g}) is above max_cast ({max_cast:g}).")

    acts = list(doc.get("acts") or [])
    if len(acts) != N_ACTS:
        errors.append(f"A season has exactly {N_ACTS} acts; this one has {len(acts)}.")
    seen_index: dict = {}
    for act in acts:
        idx = act.get("index")
        label = f"Act {idx}" if idx is not None else "An act with no index"
        seen_index[idx] = seen_index.get(idx, 0) + 1
        if not isinstance(idx, int) or not 1 <= idx <= N_ACTS:
            errors.append(f"{label}: index must be an integer 1..{N_ACTS}.")
        if not str(act.get("name", "")).strip():
            errors.append(f"{label}: name is empty.")
        opponents = list(act.get("opponents") or [])
        if not opponents:
            errors.append(f"{label}: needs at least one opponent in its pool.")
        for opp in opponents:
            errors.extend(f"{label}: {m}" for m in _validate_opponent(opp))
            warnings.extend(f"{label}: {m}" for m in _warn_opponent(opp))
    for idx, n in sorted((k, v) for k, v in seen_index.items()
                         if v > 1 and isinstance(k, int)):
        errors.append(f"Act index {idx} appears {n} times.")

    for arc in list(doc.get("arcana") or []):
        label = f"Arcana '{arc.get('name') or '(unnamed)'}'"
        if not str(arc.get("name", "")).strip():
            errors.append("An Arcana Challenge has no name.")
        unlock = arc.get("unlock_after_act")
        if not isinstance(unlock, int) or not 1 <= unlock <= N_ACTS:
            errors.append(f"{label}: unlock_after_act must be an integer 1..{N_ACTS}.")
        errors.extend(f"{label}: {m}" for m in _validate_opponent(arc, is_arcana=True))
        warnings.extend(f"{label}: {m}" for m in _warn_opponent(arc))

    warnings.extend(season_consistency_warnings(doc, roster))
    return {"errors": errors, "warnings": warnings}


def _validate_opponent(o: dict, is_arcana: bool = False) -> list[str]:
    out = []
    who = "stats" if is_arcana else f"opponent '{o.get('name') or '(unnamed)'}'"
    if not is_arcana and not str(o.get("name", "")).strip():
        out.append("an opponent has no name.")
    lvl = _num(o.get("enemy_level"))
    if lvl is None or lvl != int(lvl) or lvl < 1:
        out.append(f"{who}: enemy_level must be a positive integer.")
    hp = _num(o.get("total_hp"))
    if hp is None or hp <= 0:
        out.append(f"{who}: total_hp must be greater than 0.")
    count = _num(o.get("enemy_count", 1))
    if count is None or count != int(count) or count < 1:
        out.append(f"{who}: enemy_count must be an integer of at least 1.")
    obj = o.get("objective", "dps")
    if obj not in OBJECTIVES:
        out.append(f"{who}: objective {obj!r} is not one of {', '.join(OBJECTIVES)}.")
    for t in o.get("tags") or []:
        if t not in KNOWN_OPPONENT_TAGS:
            out.append(f"{who}: unknown tag '{t}'. Nothing in engine.py reads it, so it "
                       f"would sit in the file doing nothing.")
    if not is_arcana:
        w = _num(o.get("weight", 1.0))
        if w is None or w <= 0:
            out.append(f"{who}: pool weight must be greater than 0.")
    return out


def _warn_opponent(o: dict) -> list[str]:
    out = []
    name = o.get("name") or "(unnamed)"
    tags = set(o.get("tags") or [])
    lvl = _num(o.get("enemy_level"))
    if lvl is not None and not 60 <= lvl <= 110:
        out.append(f"{name}: enemy_level {lvl:g} sits outside the 60-110 band every real "
                   f"Theatre act has used; check it.")
    inert = sorted(t for t in tags if OPPONENT_TAGS.get(t, {}).get("kind") == "inert")
    if inert:
        out.append(f"{name}: tag(s) {', '.join(inert)} are recorded but not modelled -- "
                   f"they change no simulated outcome.")
    if "aerial_hydro" in tags and "aerial" not in tags:
        out.append(f"{name}: 'aerial_hydro' without 'aerial' grants the ward-break bonus "
                   f"but never runs the ranged-member check. Add 'aerial' unless that "
                   f"asymmetry is intended.")
    if "wants_lunar_charged" in tags and "wants_electro_charged" in tags:
        out.append(f"{name}: carries both the Electro-Charged soft want and the "
                   f"Lunar-Charged hard gate; a team satisfying the gate collects both.")
    hard = sorted(t for t in tags if t in ALL_HARD_GATE_TAGS)
    if len(hard) > 1 and not set(hard) <= set(HARD_GATE_TAGS):
        out.append(f"{name}: mixes {', '.join(hard)}. Only the HARD_GATE_TAGS members "
                   f"({', '.join(sorted(HARD_GATE_TAGS))}) count as alternatives to each "
                   f"other; wants_lunar_charged is checked separately and penalises on "
                   f"its own even when another gate is satisfied.")
    return out


def season_consistency_warnings(doc: dict, roster=None) -> list[str]:
    """Everything a season's ELEMENTS silently imply. Warnings only -- changing
    elements is exactly what happens at the start of a season; the point is that
    none of the downstream consequences should be invisible."""
    out: list[str] = []
    elements = list(doc.get("elements") or [])
    if len(elements) != 3 or any(e not in ELEMENTS for e in elements):
        return out
    guests = set(doc.get("special_guests") or [])
    opening = list(doc.get("opening_characters") or [])
    elems = set(elements)

    stub = Season(name="", elements=elements, opening_characters=[], special_guests=[])
    pairs = season_reaction_pairs(stub)
    out.append("Brilliant Blessing reactions for these elements: "
               + ", ".join(reaction_display_name(p) for p in pairs)
               + ". Changing elements changes which boons the shop can offer at all "
                 "(engine.season_reaction_pairs).")

    if roster is not None:
        by_name = {c.name: c for c in roster}
        off = sorted(c.name for c in roster
                     if c.element not in elems and c.name not in guests)
        if off:
            shown = ", ".join(off[:6]) + ("..." if len(off) > 6 else "")
            out.append(f"data/roster.json holds {len(off)} character(s) neither in the "
                       f"season's elements nor named as special guests ({shown}). The "
                       f"roster is season-filtered at build time -- re-run "
                       f"'python -m tools.build_roster' after saving.")
        missing = [n for n in opening if n not in by_name]
        if missing:
            out.append(f"Opening Character(s) not in data/roster.json: "
                       f"{', '.join(missing)}. They must exist there before a run.")
        bad_elem = [n for n in opening if n in by_name
                    and by_name[n].element not in elems and n not in guests]
        if bad_elem:
            out.append(f"Opening Character(s) off-element for this season and not listed "
                       f"as special guests: {', '.join(bad_elem)}.")

        # Which elements the ELIGIBLE roster can actually field -- not the same
        # as the season's three, because special guests are off-element by
        # design (this season's requires_overload is only satisfiable at all
        # because of the pyro guests).
        eligible = [c for c in roster if c.element in elems or c.name in guests]
        reachable = {c.element for c in eligible}
        for tag, pair in sorted(HARD_GATE_TAGS.items()):
            where = _acts_with_tag(doc, tag)
            if where and not pair <= reachable:
                out.append(f"Act(s) {where} require '{tag}' ({'+'.join(sorted(pair))}), but "
                           f"the eligible roster can only field "
                           f"{'/'.join(sorted(reachable))}. Every possible team takes "
                           f"HARD_GATE_PENALTY on those fights.")
        for tag in sorted(ACTIVATION_GATE_TAGS):
            where = _acts_with_tag(doc, tag)
            if not where:
                continue
            converters = [c.name for c in eligible if LUNAR_CHARGE_TAG in c.tags]
            enablers = [c.name for c in eligible if LUNAR_CHARGE_ENABLER_TAG in c.tags]
            if not (len(converters) >= 2 or (converters and enablers)):
                out.append(f"Act(s) {where} carry '{tag}', but the eligible roster cannot "
                           f"activate Lunar-Charged: that needs 2 converters, or 1 "
                           f"converter plus an enabler (it has {len(converters)} "
                           f"converter(s), {len(enablers)} enabler(s)). Every possible "
                           f"team takes HARD_GATE_PENALTY on those fights.")
        for tag, needed, why in TAG_SEASON_REQUIREMENTS:
            holders = sorted(c.name for c in eligible if tag in c.tags)
            if holders and not needed <= elems:
                out.append(f"Roster tag '{tag}' is now inert: {', '.join(holders)} carry "
                           f"it, but this season lacks "
                           f"{'/'.join(sorted(needed - elems))} and {why}.")

    if not {"hydro", "electro"} <= elems:
        out.append("This season does not pair hydro with electro, so "
                   "apply_blessing_state's Lunar-Charged exemption -- written against "
                   "that pair specifically -- can never fire. Nothing breaks; it is "
                   "simply dead code for this season.")
    return out


def _acts_with_tag(doc: dict, tag: str) -> str:
    hits = [str(a.get("index")) for a in doc.get("acts") or []
            if any(tag in (o.get("tags") or []) for o in a.get("opponents") or [])]
    return ", ".join(hits)


# ---------------------------------------------------------------------------
# Saving: back up, then write atomically
# ---------------------------------------------------------------------------

def save(doc: dict, path: str | Path = SEASON_PATH,
         backup_dir: str | Path | None = None) -> dict:
    """Back up, then write atomically -- both halves in ui/filesave.py, shared
    with the character editor. See that module for why the backup is a byte
    copy and why the write goes through a temp file."""
    path = Path(path)
    text = to_json_text(doc)
    json.loads(text)                       # never write anything unparseable

    backup = backup_file(path, backup_dir)
    n_bytes = atomic_write(path, text)

    load_season(path)                      # prove the simulator can still read it
    return {"path": str(path), "backup": backup, "bytes": n_bytes}
