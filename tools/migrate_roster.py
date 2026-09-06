"""One-shot: data/roster.json -> data/characters.json.

Run once, at the start of the character-editor work, so nothing in the
hand-maintained roster is lost. Safe to re-run: it refuses to clobber an
existing characters.json unless --force is passed.

The task's instruction where the old file has only a coarse number and the new
schema wants detail: "record the coarse number and mark it as unconverted
rather than inventing artifact data". That is exactly what `unconverted` is --
every one of the five artifact-derived fields is copied verbatim, `artifacts`
stays null, and build_roster hands those same numbers straight back out until
real artifact data arrives via tools/import_good.py.

Usage: python -m tools.migrate_roster [--force] [--out data/characters.json]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.archetypes import ROLE_ARCHETYPE_SEED
from tools.character_model import (OwnedCharacter, WeaponInfo, default_go_key,
                                   dump_characters)

MIGRATION_NOTE = (
    "pre-calculator hand values, copied verbatim from data/roster.json during "
    "the 2026-09-06 migration. No artifact data existed for this character at "
    "migration time, so nothing here was derived -- build_roster passes these "
    "through unchanged until `artifacts` is populated."
)

# The five coarse fields Invariant 7 allows, plus their roster.json defaults.
UNCONVERTED_FIELDS = {
    "build_rv": 0.7, "main_stat_weight": 1.0, "set_quality": 1.0,
    "crit_value": None, "er_ok": True,
}


def migrate(roster_path: str = "data/roster.json") -> list[OwnedCharacter]:
    raw = json.loads(Path(roster_path).read_text(encoding="utf-8"))
    entries = raw["characters"] if isinstance(raw, dict) else raw

    out = []
    for c in entries:
        name = c["name"]
        role = c["role"]
        out.append(OwnedCharacter(
            name=name,
            element=c["element"],
            rarity=int(c.get("rarity", 5)),
            role=role,
            weapon_type="",                       # GOOD does not carry it either
            go_key=default_go_key(name),
            owned=True,
            is_trial=bool(c.get("is_trial", False)),
            is_support_cast=bool(c.get("is_support_cast", False)),
            level=int(c.get("level", 90)),
            constellation=int(c.get("constellation", 0)),
            # roster.json only ever had the average, so the three real talent
            # levels are unknown; the override preserves the exact old number.
            talents={"auto": 0, "skill": 0, "burst": 0},
            talent_avg_override=float(c.get("talent_avg", 8.0)),
            weapon=WeaponInfo(quality=float(c.get("weapon_quality", 0.7))),
            # 1.0 across the board on purpose: kit quality encodes the USER's
            # judgement about kits, so migration must not invent it. Assigning
            # ~10 worked examples is a separate, explicit step.
            kit_quality=1.0,
            archetype=ROLE_ARCHETYPE_SEED.get(role, "atk_support"),
            archetype_reviewed=False,             # a seed from role, not a decision
            preferred_sets=[],
            artifacts=None,
            unconverted={"reason": MIGRATION_NOTE,
                         **{k: c.get(k, d) for k, d in UNCONVERTED_FIELDS.items()}},
            tags=list(c.get("tags") or []),
            buff_elements=list(c.get("buff_elements") or []),
        ))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--roster", default="data/roster.json")
    ap.add_argument("--out", default="data/characters.json")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing characters.json")
    args = ap.parse_args()

    dest = Path(args.out)
    if dest.exists() and not args.force:
        raise SystemExit(f"{dest} already exists -- pass --force to overwrite. "
                         f"(This is a one-shot migration; re-running it would "
                         f"discard every edit made since.)")

    chars = migrate(args.roster)
    dump_characters(chars, dest)
    n_seeded = sum(1 for c in chars if not c.archetype_reviewed)
    print(f"migrated {len(chars)} characters -> {dest}")
    print(f"  all {len(chars)} carry `unconverted` hand values (no artifact data yet)")
    print(f"  {n_seeded} have an archetype seeded from role, flagged "
          f"archetype_reviewed=false -- review before trusting a derived build_rv")
    print(f"  kit_quality seeded at 1.0 for everyone; assign real values by hand")


if __name__ == "__main__":
    main()
