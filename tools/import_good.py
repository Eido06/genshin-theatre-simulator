"""Genshin Optimizer (GOOD) export -> data/characters.json.

Inspected against the user's real export (GOOD format v3, dbVersion 26, source
"Genshin Optimizer", 51 characters / 54 weapons / 434 artifacts) rather than a
remembered schema.

WHAT IS IMPORTED: artifacts always; weapon name/level/refinement only with
--import-weapons, and never `quality`.

WHERE WEAPONS ACTUALLY LIVE, since this was queried directly (2026-09-06,
Task G2). GOOD stores weapons in a TOP-LEVEL `weapons` array, each entry
carrying a `location` naming the character it is equipped to -- exactly the
same shape as `artifacts`, and NOT nested inside each character entry. An
importer that looked for a per-character weapon field would find nothing and
silently fall back to a default, which is a real failure mode worth ruling out
by hand. It was ruled out here: `classify_weapons` reads that array and reports
what is in it, so the claim below is a measurement this module can re-take, not
a remembered fact.

WHAT IT MEASURED, and why weapons are still not imported by default -- the
export's character and weapon blocks are bulk-defaulted, not real account
state, and importing them would overwrite good hand data with placeholders:

  weapons       48 of 51 equipped weapons are starter whites (WasterGreatsword,
                DullBlade, HuntersBow, ApprenticesNotes, BeginnersProtector),
                ALL at exactly Lv70/ascension 4/R1 -- nobody levels a Waster
                Greatsword to 70, and nobody levels thirty of them to the same
                70. Only Arlecchino (CrimsonMoonsSemblance), Kazuha
                (FreedomSworn) and Bennett (AquilaFavonia) hold a real weapon.
  talents       uniformly 9/9/9 for everyone except Arlecchino (10/10/10).
  level         uniformly 90, but the hand roster has Diona 60, Beidou 60,
                Neuvillette 70, Qiqi 70, Xingqiu 80, Fischl 80 ...
  constellation uniformly 0, but the hand roster has Xingqiu C6, Barbara C6,
                Fischl C6, Yae Miko C1, Arlecchino C2.

The last two are the tell: the export disagrees with hand data in exactly the
"everything is at its default" direction, so its character block carries no
information. Artifacts, by contrast, are clearly real -- 434 pieces across
varied sets, main stats and substats, 229 of them equipped across all 51
characters.

AND THE PART THAT MATTERS FOR tools/strength.py: even a perfect weapon import
would not derive `crit_value` or `er_ok`, because a GOOD weapon entry carries
only `key`/`level`/`ascension`/`refinement` -- there is no substat key and no
substat value anywhere in the format. Turning "FreedomSworn" into "+198 EM"
needs a weapon stat table GO ships in its own code and not in its export. So
the weapon's CR/CD/ER contribution is unavailable by import at ANY setting;
it has to be hand-entered as `nonartifact_crit`/`nonartifact_er`, or a weapon
stat table has to be built. See docs/strength_model.md.

Usage:
  python -m tools.import_good <export.json> [--dry-run] [--seed-preferred-sets]
                                            [--import-weapons] [--weapons-only]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.character_model import (ArtifactPiece, OwnedCharacter, dump_characters,
                                   load_characters)

EXPECTED_FORMAT = "GOOD"
SUPPORTED_VERSIONS = (2, 3)


def _pieces_for(export: dict) -> dict[str, list[ArtifactPiece]]:
    """Equipped artifacts, grouped by the GO character key they sit on.

    Substats with an empty `key` are skipped: a +0 five-star piece has unrolled
    substat slots, and the real export carries 124 of them. They are absence,
    not a stat worth zero."""
    by_char: dict[str, list[ArtifactPiece]] = {}
    for a in export.get("artifacts", []):
        loc = a.get("location") or ""
        if not loc:
            continue                      # in the bag, not equipped
        subs = {s["key"]: float(s["value"]) for s in a.get("substats", [])
                if s.get("key")}
        by_char.setdefault(loc, []).append(ArtifactPiece(
            slot=a["slotKey"], set_key=a["setKey"], level=int(a.get("level", 0)),
            main=a["mainStatKey"], rarity=int(a.get("rarity", 5)), substats=subs))
    return by_char


# The five 1-star starter weapons. Every one of them has NO secondary stat at
# all (1-star weapons are base-ATK only), so a character genuinely holding one
# contributes exactly zero CR/CD/ER from their weapon -- which is why a block
# made almost entirely of these cannot be distinguished from "the user never
# scanned weapons" by looking at the numbers alone. It is distinguished by the
# uniformity instead: see _uniform below.
STARTER_WEAPONS = frozenset({
    "WasterGreatsword", "DullBlade", "HuntersBow", "ApprenticesNotes",
    "BeginnersProtector",
})


def weapons_by_location(export: dict) -> dict[str, dict]:
    """Equipped weapons, keyed by the GO character key they sit on.

    GOOD's weapons are a top-level array with a `location`, the same shape as
    artifacts -- not a field on each character. Unequipped weapons have an
    empty `location` and are skipped, exactly as _pieces_for skips bagged
    artifacts."""
    out: dict[str, dict] = {}
    for w in export.get("weapons", []):
        loc = w.get("location") or ""
        if loc:
            out[loc] = w
    return out


def _uniform(values: list) -> bool:
    """Every non-starter-holder aside, do these all agree? A block where they
    do is a default, not thirty independent coincidences."""
    return len(set(values)) <= 1 and bool(values)


def classify_weapons(export: dict) -> dict:
    """Is this export's weapon block real account state, or bulk defaults?

    Reported rather than assumed, because the answer decides whether importing
    weapons would improve the data or destroy it, and because an importer that
    merely FAILED to find the weapons would produce the identical-looking
    "everybody has a starter white" result. Distinguishing the two is the whole
    point of reading the array instead of trusting a docstring.
    """
    equipped = weapons_by_location(export)
    starters = {k: w for k, w in equipped.items() if w.get("key") in STARTER_WEAPONS}
    real = {k: w for k, w in equipped.items() if w.get("key") not in STARTER_WEAPONS}
    lvls = [w.get("level") for w in starters.values()]
    ascs = [w.get("ascension") for w in starters.values()]
    refs = [w.get("refinement") for w in starters.values()]
    suspect = bool(starters) and len(starters) >= 2 * max(1, len(real)) and         _uniform(lvls) and _uniform(ascs) and _uniform(refs)
    return {
        "n_in_export": len(export.get("weapons", [])),
        "n_equipped": len(equipped),
        "starters": sorted(starters),
        "real": sorted((k, w.get("key"), w.get("level"), w.get("refinement"))
                       for k, w in real.items()),
        "starter_level": lvls[0] if lvls else None,
        "starter_ascension": ascs[0] if ascs else None,
        "bulk_defaulted": suspect,
        # GOOD has no substat key/value on a weapon entry at any version this
        # importer supports. Stated as data so a caller does not have to know it.
        "carries_substats": False,
    }


def render_weapon_classification(info: dict) -> str:
    lines = [f"weapons: {info['n_equipped']} equipped of {info['n_in_export']} "
             f"in the export (top-level `weapons` array, keyed by `location`)"]
    if info["real"]:
        lines.append(f"  real weapons ({len(info['real'])}): " +
                     ", ".join(f"{loc} -> {key} R{ref} Lv{lvl}"
                               for loc, key, lvl, ref in info["real"]))
    if info["starters"]:
        lines.append(f"  starter whites ({len(info['starters'])}): all at "
                     f"Lv{info['starter_level']}/ascension {info['starter_ascension']}")
    if info["bulk_defaulted"]:
        lines.append("  -> BULK-DEFAULTED, not account state. The starter block is "
                     "uniform in level, ascension and refinement, which no real "
                     "account produces. Weapons stay OFF by default.")
    else:
        lines.append("  -> looks like real account state; --import-weapons is "
                     "worth considering.")
    lines.append("  NOTE: a GOOD weapon entry carries no substat key and no substat "
                 "value at all, so importing weapons cannot derive crit_value or "
                 "er_ok even when the weapons ARE real. See this module's docstring.")
    return "\n".join(lines)


def _seed_sets(pieces: list[ArtifactPiece]) -> list[str]:
    """Any set the character already wears 4+ pieces of, as a starting guess.

    Off by default. Seeding makes set_quality self-fulfilling (whatever is
    equipped scores 1.0), which hides a genuinely off-set build -- so the honest
    default is an empty preferred_sets that scores the off-set floor until the
    user says what the right set actually is."""
    counts: dict[str, int] = {}
    for p in pieces:
        counts[p.set_key] = counts.get(p.set_key, 0) + 1
    return sorted(s for s, n in counts.items() if n >= 4)


def import_export(export_path: str, characters_path: str,
                  seed_preferred_sets: bool = False,
                  import_weapons: bool = False,
                  ) -> tuple[list[OwnedCharacter], dict]:
    export = json.loads(Path(export_path).read_text(encoding="utf-8"))
    fmt, version = export.get("format"), export.get("version")
    if fmt != EXPECTED_FORMAT:
        raise SystemExit(f"{export_path}: format {fmt!r}, expected {EXPECTED_FORMAT!r}")
    if version not in SUPPORTED_VERSIONS:
        raise SystemExit(f"{export_path}: GOOD version {version!r}; this importer "
                         f"was written against {SUPPORTED_VERSIONS}. Inspect the "
                         f"file before trusting a blind import.")

    chars = load_characters(characters_path)
    pieces = _pieces_for(export)
    weapons = weapons_by_location(export)
    export_keys = {c["key"] for c in export.get("characters", [])}

    stats = {"matched": [], "no_artifacts": [], "absent": [], "seeded_sets": [],
             "weapons": classify_weapons(export), "weapons_set": []}
    for c in chars:
        key = c.go_key
        got = pieces.get(key)
        if key not in export_keys:
            stats["absent"].append(c.name)
            continue
        if not got:
            stats["no_artifacts"].append(c.name)
            continue
        c.artifacts = sorted(got, key=lambda p: p.slot)
        stats["matched"].append((c.name, len(got)))
        if seed_preferred_sets and not c.preferred_sets:
            seeded = _seed_sets(got)
            if seeded:
                c.preferred_sets = seeded
                stats["seeded_sets"].append((c.name, seeded))

    if import_weapons:
        for c in chars:
            w = weapons.get(c.go_key)
            if not w:
                continue
            before = (c.weapon.name, c.weapon.level, c.weapon.refinement)
            # Updated IN PLACE, never replaced: `quality` is a hand-calibrated
            # scale GO has no equivalent of, and constructing a fresh
            # WeaponInfo here would reset it to the dataclass default.
            c.weapon.name = w.get("key", "")
            c.weapon.level = int(w.get("level", c.weapon.level))
            c.weapon.refinement = int(w.get("refinement", c.weapon.refinement))
            after = (c.weapon.name, c.weapon.level, c.weapon.refinement)
            if before != after:
                stats["weapons_set"].append((c.name, before, after))

    known = {c.go_key for c in chars}
    stats["in_export_only"] = sorted(export_keys - known)
    return chars, stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("export", help="path to the Genshin Optimizer GOOD export")
    ap.add_argument("--characters", default="data/characters.json")
    ap.add_argument("--dry-run", action="store_true", help="report, write nothing")
    ap.add_argument("--seed-preferred-sets", action="store_true",
                    help="guess preferred_sets from any 4pc already equipped "
                         "(off by default -- see _seed_sets)")
    ap.add_argument("--import-weapons", action="store_true",
                    help="also import weapon name/level/refinement (never "
                         "`quality`). Off by default -- run without it first and "
                         "read the weapon classification block.")
    ap.add_argument("--weapons-only", action="store_true",
                    help="report the weapon classification and exit, writing "
                         "nothing. The cheapest way to re-check whether this "
                         "export's weapon block is real account state.")
    args = ap.parse_args()

    if args.weapons_only:
        export = json.loads(Path(args.export).read_text(encoding="utf-8"))
        print(render_weapon_classification(classify_weapons(export)))
        return

    chars, stats = import_export(args.export, args.characters,
                                 args.seed_preferred_sets, args.import_weapons)

    matched = stats["matched"]
    full = [n for n, k in matched if k == 5]
    partial = [(n, k) for n, k in matched if k < 5]
    print(f"matched {len(matched)} characters with equipped artifacts "
          f"({len(full)} with a full 5-piece set)")
    if partial:
        print(f"  partial sets: {partial}")
    if stats["no_artifacts"]:
        print(f"  in export but nothing equipped: {stats['no_artifacts']}")
    if stats["absent"]:
        print(f"  NOT in the export at all ({len(stats['absent'])}) -- these keep "
              f"their `unconverted` hand values: {stats['absent']}")
    if stats["in_export_only"]:
        print(f"  in the export but not in characters.json "
              f"({len(stats['in_export_only'])}): {stats['in_export_only']}")
    if stats["seeded_sets"]:
        print(f"  seeded preferred_sets for {len(stats['seeded_sets'])} characters")
    print()
    print(render_weapon_classification(stats["weapons"]))
    if stats["weapons_set"]:
        print(f"\n  --import-weapons: {len(stats['weapons_set'])} character(s) "
              f"gained or changed a weapon:")
        for name, before, after in stats["weapons_set"]:
            print(f"    {name}: {before[0] or '(unset)'} R{before[2]} Lv{before[1]}"
                  f"  ->  {after[0]} R{after[2]} Lv{after[1]}")
    elif args.import_weapons:
        print("\n  --import-weapons: nothing changed.")

    print("\n  (talents/level/constellation deliberately NOT imported, and weapon "
          "`quality` is never imported at any setting -- see this module's docstring)")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return
    dump_characters(chars, args.characters)
    print(f"\nwrote {args.characters}")


if __name__ == "__main__":
    main()
