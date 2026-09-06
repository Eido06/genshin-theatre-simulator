"""Old hand-assigned build values vs. newly derived ones, largest disagreement
first.

The single most valuable check in the character-editor work: if the calculator
says a character the user rated `build_rv: 1.15` is actually 0.6, one of the two
is wrong and it is worth knowing which BEFORE the new numbers go into the sim.
Some rows will be calculator bugs; some will be the original estimate being
generous or harsh. This script reports; it never picks a side.

The "old" side defaults to data/reference_roster.json, which is the frozen
byte-for-byte copy of the hand-maintained roster taken before any of this
existed -- so it stays a valid comparison baseline even after
data/roster.json has been regenerated.

Usage: python -m tools.compare_roster [--old data/reference_roster.json]
"""

from __future__ import annotations

import argparse

from models import load_roster, load_season
from tools.build_roster import build, provenance_report

FIELDS = ("build_rv", "crit_value", "main_stat_weight", "set_quality", "er_ok",
          "kit_quality")

# The subset the CALCULATOR is responsible for. kit_quality is deliberately not
# in it: it is hand data in characters.json, passed straight through for every
# character whether or not they have artifacts, so an edit to it is expected to
# show up in the table and must NOT trip the passthrough sanity check below.
# (It did, until 2026-09-06 -- two kit_quality edits read as "the passthrough
# path is not passing values through", which is a scary message for a benign
# cause.)
DERIVED_FIELDS = ("build_rv", "crit_value", "main_stat_weight", "set_quality",
                  "er_ok")

# How much a field has to move to be worth the user's attention. Invariant 7
# puts the noise floor of this whole model at roughly +-15%, so anything under
# that is not a disagreement worth adjudicating.
NOTABLE = 0.15


def _source(src_of: dict, field: str, name: str) -> str:
    """Where this row's NEW value came from, in build_roster.FIELD_SOURCES terms.

    Only er_ok and set_quality can decline, so only they are tracked per
    character; build_rv / crit_value / main_stat_weight always derive when
    artifacts exist, and kit_quality never derives at all."""
    if field in src_of:
        return src_of[field].get(name, "derived")
    return "derived" if field in DERIVED_FIELDS else "hand"


def _delta(field: str, old, new) -> float | None:
    """A single comparable magnitude per field. None means 'no old value to
    compare against', which is not the same as 'they agree'."""
    if old is None and new is None:
        return None
    if field == "er_ok":
        return 0.0 if old == new else 1.0
    if old is None or new is None:
        return None
    return abs(float(new) - float(old))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--old", default="data/reference_roster.json")
    ap.add_argument("--characters", default="data/characters.json")
    ap.add_argument("--season", default="data/season.json")
    args = ap.parse_args()

    old_by_name = {c.name: c for c in load_roster(args.old)}
    new_list, owned = build(args.characters, args.season)
    new_by_name = {c.name: c for c in new_list}
    has_artifacts = {c.name for c in owned if c.has_artifacts}

    # Where each declinable field's value actually came from. Without this the
    # table cannot be read: a `set_quality` row that says "no change" might mean
    # the calculator confirmed the hand value, or might mean it declined and
    # handed the hand value straight back. Those are very different facts to
    # take into an adoption decision.
    season = load_season(args.season)
    prov = provenance_report(owned, season)
    src_of = {f: {n: s for s, names in sources.items() for n in names}
              for f, sources in prov.items()}

    rows = []
    for name in sorted(new_by_name):
        if name not in old_by_name:
            continue
        o, n = old_by_name[name], new_by_name[name]
        for f in FIELDS:
            ov, nv = getattr(o, f), getattr(n, f)
            d = _delta(f, ov, nv)
            if d is None or d == 0:
                continue
            rows.append((d, name, f, ov, nv, name in has_artifacts,
                         _source(src_of, f, name)))

    rows.sort(reverse=True, key=lambda r: (r[0], r[1], r[2]))

    derived = [r for r in rows if r[5]]
    passthrough = [r for r in rows if not r[5]]

    print(f"\n{'char':<14} {'field':<18} {'old':>9} {'new':>9} {'delta':>8}  source")
    print("-" * 78)
    for d, name, f, ov, nv, _, src in derived:
        flag = "  <-- notable" if d >= NOTABLE else ""
        print(f"{name:<14} {f:<18} {str(ov):>9} {str(nv):>9} {d:>8.3f}  "
              f"{src:<12}{flag}")

    n_notable = sum(1 for r in derived if r[0] >= NOTABLE)
    print(f"\n{len(derived)} differing fields across "
          f"{len({r[1] for r in derived})} characters with real artifact data; "
          f"{n_notable} exceed the {NOTABLE} notability floor.")

    # Only the calculator's own fields belong in this check -- see DERIVED_FIELDS.
    stale = [r for r in passthrough if r[2] in DERIVED_FIELDS]
    hand = [r for r in passthrough if r[2] not in DERIVED_FIELDS]
    if stale:
        print(f"{len(stale)} differences on characters WITHOUT artifact data "
              f"-- these should be zero; a non-zero count means the passthrough "
              f"path is not passing values through: "
              f"{sorted({r[1] for r in stale})}")
    else:
        print("0 unexpected differences on characters without artifact data, as "
              "expected (their `unconverted` hand values are passed through "
              "verbatim).")
    if hand:
        print(f"{len(hand)} further differences on those characters are in "
              f"hand-maintained fields the calculator never derives "
              f"({', '.join(sorted({r[2] for r in hand}))}) -- edits, not drift: "
              f"{sorted({r[1] for r in hand})}")

    # The part of the table that CANNOT be read as "the calculator disagrees".
    print()
    for f in ("er_ok", "set_quality"):
        names = sorted(n for n, src in src_of.get(f, {}).items()
                       if src in ("hand", "assumed"))
        if names:
            print(f"NOT derived for {len(names)} character(s) -- any {f} shown "
                  f"above is the carried hand value, not a measurement: "
                  f"{', '.join(names)}")


if __name__ == "__main__":
    main()
