"""data/characters.json -> data/roster.json.

The one place the account becomes a season roster. Runs at EDIT time only:
nothing in the simulator imports this module, and the file it writes is the same
schema engine.py has always read, so the fight model is untouched by everything
upstream of here (CLAUDE.md Invariant 7).

Three things happen, in this order:

  1. VALIDATE (tools/validate_characters.py) -- and refuse to write anything if
     it fails. A typo should stop the pipeline, not quietly ship a wrong roster.
  2. FILTER to the season: element in season.elements, or a named special guest.
     This is why is_opening/is_special_guest are NOT stored in characters.json --
     they are season facts, stamped here from season.json every build, so a
     stale flag from last season cannot survive a season change.
  3. DERIVE the five coarse artifact fields from real artifacts
     (tools/strength.py), or pass through the `unconverted` hand values for
     characters that have none.

Usage:
  python -m tools.build_roster                 # write data/roster.json
  python -m tools.build_roster --check         # validate + diff, write nothing
  python -m tools.build_roster --explain Mona  # show the derivation, step by step
  python -m tools.build_roster --prefer-unconverted   # ignore artifacts entirely
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from models import Character, load_season
from tools.character_model import OwnedCharacter, load_characters
from tools.strength import DECLINABLE_FIELDS, derive
from tools.validate_characters import season_eligible, validate

DEFAULT_SEASON = "data/season.json"
DEFAULT_OUT = "data/roster.json"

# Fields are omitted from the output whenever they equal the dataclass default,
# which is what keeps roster.json as terse and readable as the hand-written one
# it replaces. Order here is the column order in the emitted file.
_FIELD_ORDER = ("name", "element", "role", "rarity", "level", "talent_avg",
                "constellation", "weapon_quality", "kit_quality", "build_rv",
                "crit_value", "main_stat_weight", "set_quality", "er_ok",
                "tags", "buff_elements", "is_opening", "is_trial",
                "is_support_cast", "is_special_guest")

_HEADER = (
    "GENERATED FILE -- DO NOT EDIT BY HAND. Produced by tools/build_roster.py "
    "from data/characters.json (directly, or through the character editor: "
    "python main.py -> 2). Edit that file, not this one; the next build "
    "overwrites anything changed here, silently and without a diff. "
    "is_opening/is_special_guest are stamped from the season file each build, so "
    "they can never go stale across a season change."
)
# Which side of the round-trip these numbers came from. Recorded in the file so
# it is self-describing: "derived" and "hand" can differ substantially (see
# tools/compare_roster.py), and a roster that does not say which one it holds is
# a number nobody can interpret six months later.
_MODE_NOTE = {
    False: "Build values DERIVED from artifacts in data/characters.json.",
    True: ("Build values are the HAND-ASSIGNED `unconverted` ones "
           "(--prefer-unconverted). Run without that flag to adopt the "
           "artifact-derived values; compare them first with "
           "python -m tools.compare_roster."),
}


# ---------------------------------------------------------------------------
# What a DECLINED derivation writes to roster.json (decided 2026-09-06, Task G2)
# ---------------------------------------------------------------------------
#
# tools/strength.py can decline on `er_ok` and `set_quality` when the input it
# needs is missing (CLAUDE.md Invariant 7: "a derivation whose inputs are
# missing should decline, not guess"). roster.json has no third state to write
# -- engine.py reads a bool and a float -- so something concrete has to go in,
# and the choice matters:
#
#   default True/1.0  every unknown gets a free pass and a real problem never
#                     surfaces. Rejected as a POLICY, but see below.
#   default False/0.7 halves offense (er_ok) or docks it 30% (set_quality) for
#                     characters that may be perfectly fine. This is the option
#                     that already misfired once: deriving er_ok from an
#                     artifact-only ER total produced 17 confident, wrong
#                     `False`s. Rejected.
#   carry the hand    CHOSEN. The `unconverted` block is the pre-calculator
#   value             hand value, i.e. the user's own assertion about a
#                     character they built. It is real information, it is
#                     exactly what the roster held before the calculator
#                     existed, so adopting a derived roster cannot silently
#                     move a field the calculator did not actually derive.
#   refuse to write   safest and unusable: it would drop the character out of
#   the character     the roster entirely, and the current season is already
#                     under min_cast.
#
# The permissive default is still what happens when there is NO hand value
# (a character added after the migration, so no `unconverted` block). That case
# is reported as "assumed" rather than "hand", because it is the one place a
# free pass genuinely is being handed out and it must not read the same as a
# value someone stood behind.
FIELD_SOURCES = ("derived", "hand", "assumed", "unconverted")

# Used only when there is no hand value at all. Deliberately the permissive
# end of each field, for the reason in the paragraph above.
_DECLINE_DEFAULTS = {"er_ok": True, "set_quality": 1.0}


def _fallback(c: OwnedCharacter, field: str):
    """The substitute for a declined field, plus which of FIELD_SOURCES it is."""
    default = _DECLINE_DEFAULTS[field]
    u = c.unconverted or {}
    if u.get(field) is not None:
        value = u[field]
        return (bool(value) if isinstance(default, bool) else float(value)), "hand"
    return default, "assumed"


def _note(provenance: dict | None, field: str, source: str,
          explain: list[str] | None, message: str) -> None:
    if provenance is not None:
        provenance[field] = source
    if explain is not None:
        explain.append(message)


def _build_character(c: OwnedCharacter, season, prefer_unconverted: bool,
                     explain: list[str] | None = None,
                     provenance: dict | None = None) -> Character:
    """One OwnedCharacter -> one simulator Character.

    `provenance`, when given, is filled with where each DECLINABLE field's
    value actually came from -- see `FIELD_SOURCES`. roster.json holds bare
    numbers with no room to say "this one is a fallback", so the fact has to
    travel beside the file or it does not travel at all.
    """
    use_artifacts = c.has_artifacts and not prefer_unconverted
    if use_artifacts:
        d = derive(c, explain)
        build_rv, msw = d.build_rv, d.main_stat_weight
        set_quality, crit_value, er_ok = d.set_quality, d.crit_value, d.er_ok
        # Per-field fallback, not all-or-nothing: every field that IS derivable
        # still comes from the real artifacts. A field that declined takes the
        # documented substitute below and is recorded in `provenance`.
        if not d.er_derivable:
            er_ok, src = _fallback(c, "er_ok")
            _note(provenance, "er_ok", src, explain,
                  f"er_ok <- {src}: {er_ok}")
        elif provenance is not None:
            provenance["er_ok"] = "derived"
        if not d.set_quality_derivable:
            set_quality, src = _fallback(c, "set_quality")
            _note(provenance, "set_quality", src, explain,
                  f"set_quality <- {src}: {set_quality} "
                  f"(derivation declined; ceiling was {d.set_quality_ceiling})")
        elif provenance is not None:
            provenance["set_quality"] = "derived"
    else:
        u = c.unconverted or {}
        build_rv = float(u.get("build_rv", 0.7))
        msw = float(u.get("main_stat_weight", 1.0))
        set_quality = float(u.get("set_quality", 1.0))
        crit_value = u.get("crit_value")
        crit_value = None if crit_value is None else float(crit_value)
        er_ok = bool(u.get("er_ok", True))
        if provenance is not None:
            provenance.update({f: "unconverted" for f in DECLINABLE_FIELDS})
        if explain is not None:
            explain.append(f"--- {c.name} --- no artifact data; passing through "
                           f"`unconverted` hand values verbatim")

    tags = list(c.tags)
    # The hexerei tag is emitted ONLY when the unlock is actually done. The
    # engine gate keys off the tag, so an un-unlocked Hexerei character
    # contributes nothing -- which is correct: the buff genuinely does not
    # exist on that account until the Witch's Homework quest is finished.
    if c.kit_unlocks.get("hexerei") and "hexerei" not in tags:
        tags.append("hexerei")

    return Character(
        name=c.name, element=c.element, role=c.role, rarity=c.rarity,
        level=c.level, talent_avg=c.talent_avg, constellation=c.constellation,
        weapon_quality=c.weapon.quality,
        build_rv=build_rv, main_stat_weight=msw, set_quality=set_quality,
        crit_value=crit_value, er_ok=er_ok,
        kit_quality=c.kit_quality,
        tags=tags, buff_elements=list(c.buff_elements),
        is_opening=c.name in season.opening_characters,
        is_trial=c.is_trial,
        is_support_cast=c.is_support_cast,
        is_special_guest=c.name in season.special_guests,
    )


# Public name for the one place an OwnedCharacter becomes a simulator Character.
# ui/character_schema.py calls it for the live derivation preview: a second copy
# of this mapping in the editor would drift within a session or two, and the
# user would be calibrating kit_quality/archetype against numbers the simulator
# never sees -- the same failure the season editor's derive-matches-engine rule
# exists to prevent.
build_character = _build_character


def build(characters_path: str, season_path: str, prefer_unconverted: bool = False,
          verbose: bool = True) -> tuple[list[Character], list[OwnedCharacter]]:
    chars = load_characters(characters_path)
    season = load_season(season_path)

    report = validate(chars, season)
    if verbose and (report.warnings or report.errors):
        print(report.render())
    if not report.ok:
        raise SystemExit(f"\n{len(report.errors)} validation error(s) -- nothing written.")

    eligible = season_eligible(chars, season)
    # Name order. Verified at N=40 that roster order does not change any
    # RunResult field (see test_anchors.roster_order_independent_ok, which keeps
    # that true), so sorting costs nothing and buys a stable, reviewable diff
    # every time the file is regenerated.
    eligible.sort(key=lambda c: c.name)
    built = [_build_character(c, season, prefer_unconverted) for c in eligible]
    return built, eligible


def provenance_report(chars: list[OwnedCharacter], season,
                      prefer_unconverted: bool = False) -> dict:
    """Which characters' declinable fields are NOT actually derived.

    Printed on every build. A silently defaulted `er_ok` is the single most
    consequential invisible value in this pipeline -- engine.py turns a wrong
    `False` straight into a flat ER_FAIL_OFFENSE_MULT and a wrong `True` hides
    a real problem forever -- so it does not get to be silent."""
    by_field: dict[str, dict[str, list[str]]] = {
        f: {s: [] for s in FIELD_SOURCES} for f in DECLINABLE_FIELDS}
    for c in chars:
        prov: dict = {}
        _build_character(c, season, prefer_unconverted, provenance=prov)
        for f in DECLINABLE_FIELDS:
            by_field[f][prov.get(f, "derived")].append(c.name)
    return by_field


def render_provenance(by_field: dict) -> str:
    lines = ["field provenance (which values the calculator actually DERIVED):"]
    for f, sources in by_field.items():
        n_total = sum(len(v) for v in sources.values())
        n_derived = len(sources["derived"])
        lines.append(f"  {f}: {n_derived}/{n_total} derived")
        for source, label in (
                ("hand", "declined -> carried the `unconverted` hand value"),
                ("assumed", "declined -> NO hand value either; assumed the "
                            "permissive default"),
                ("unconverted", "no artifacts at all; whole build passed through")):
            names = sources[source]
            if names:
                lines.append(f"    {len(names):>2} {label}: {', '.join(names)}")
    return "\n".join(lines)


# Always emitted, even when they happen to equal a dataclass default -- a
# character without a name/element/role is unreadable, and "hydro"/"dps" being
# the constructor defaults is an accident of the dataclass, not a meaning.
_ALWAYS_EMIT = ("name", "element", "role")

_DEFAULTS = Character(name="", element="hydro", role="dps")


def _to_json(ch: Character) -> dict:
    out = {}
    for f in _FIELD_ORDER:
        v = getattr(ch, f)
        if f not in _ALWAYS_EMIT and v == getattr(_DEFAULTS, f):
            continue
        out[f] = v
    return out


def render(characters: list[Character], prefer_unconverted: bool = False) -> str:
    """One character per line, defaults omitted -- the same shape as the
    hand-written roster.json, so a human can still read and diff it.

    Deterministic by construction: fixed key order, fixed character order, and
    every derived float already rounded in strength._round. This file feeds a
    CRN-based simulator, so a value that wobbled between builds would
    desynchronise paired comparisons (Invariant 1) for a reason nobody would
    think to look for -- test_anchors.calculator_deterministic_ok locks it in.
    """
    header = f"{_HEADER} {_MODE_NOTE[prefer_unconverted]}"
    lines = ["{", f'  "_comment": {json.dumps(header)},', '  "characters": [']
    body = [f"    {json.dumps(_to_json(c), ensure_ascii=False)}" for c in characters]
    lines.append(",\n".join(body))
    lines.append("  ]")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--characters", default="data/characters.json")
    ap.add_argument("--season", default=DEFAULT_SEASON)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--check", action="store_true",
                    help="validate and report, write nothing")
    ap.add_argument("--prefer-unconverted", action="store_true",
                    help="ignore artifacts; use the migrated hand values. The "
                         "one-flag revert if a derived roster looks wrong.")
    ap.add_argument("--explain", metavar="NAME",
                    help="print the full derivation for one character and exit")
    args = ap.parse_args()

    if args.explain:
        chars = load_characters(args.characters)
        season = load_season(args.season)
        match = [c for c in chars if c.name.lower() == args.explain.lower()]
        if not match:
            raise SystemExit(f"no character named {args.explain!r}")
        log: list[str] = []
        built = _build_character(match[0], season, args.prefer_unconverted, log)
        print("\n".join(log))
        print(f"\n-> {json.dumps(_to_json(built), ensure_ascii=False)}")
        return

    built, eligible = build(args.characters, args.season, args.prefer_unconverted)
    text = render(built, args.prefer_unconverted)

    n_derived = sum(1 for c in eligible if c.has_artifacts and not args.prefer_unconverted)
    print(f"\n{len(built)} season-eligible characters "
          f"({n_derived} derived from artifacts, {len(built) - n_derived} passed "
          f"through from `unconverted`)")
    season = load_season(args.season)
    print()
    print(render_provenance(provenance_report(eligible, season,
                                              args.prefer_unconverted)))

    dest = Path(args.out)
    if args.check:
        old = dest.read_text(encoding="utf-8") if dest.exists() else ""
        print(f"--check: {'IDENTICAL to' if old == text else 'DIFFERS from'} {dest} "
              f"(nothing written)")
        return
    dest.write_text(text, encoding="utf-8")
    print(f"wrote {dest}")


if __name__ == "__main__":
    main()
