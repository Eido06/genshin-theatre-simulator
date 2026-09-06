"""data/characters.json: the ACCOUNT, as opposed to data/roster.json's
season-eligible subset.

Deliberately a separate loader from models.load_roster. The simulator's
Character is the *output* of this pipeline and must stay exactly the shape
engine.py already understands; this module is the *input*, and is free to hold
detail (per-artifact substats, unlock state, archetype) that the fight model is
forbidden to see by CLAUDE.md Invariant 7.

Hand-editability is a requirement, not a nice-to-have: the user maintains this
project's data by hand and reads the code to understand the game. Hence plain
JSON, `_`-prefixed comment keys allowed anywhere, and a `schema_version` so a
future change can migrate rather than silently misread.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from tools.archetypes import ARCHETYPES, SLOTS

SCHEMA_VERSION = 1

DEFAULT_PATH = "data/characters.json"

# Verified 2026-09-06 against game8/gamewith coverage of the 6.2 (Luna III) and
# 6.7 (Luna VIII) updates. Both are PERMANENT, per-character, account-level
# unlocks gated behind a quest -- NOT per-season Theatre buffs, so a season
# change does not invalidate them and they need no season-scoped storage.
#
#   witchs_revelation -- own the character at Lv70+, finish their Barbeloth
#                        quest at the Court of Fontaine. Binary, not leveled,
#                        mostly a self-buff. Always on once unlocked.
#   hexerei           -- "Witch's Homework" quest per character. Binary and
#                        permanent to UNLOCK, but the effect only fires with
#                        2+ Hexerei characters in the same party, so it is a
#                        team-composition gate at fight time (engine.py's
#                        HEXEREI_TAG), not a flat per-character multiplier.
#
# Used only to warn when an unlock is ticked for a character who cannot have
# it; nothing here gates the simulation.
WITCHS_REVELATION_CHARACTERS = frozenset({
    "Wriothesley", "Yae Miko", "Qiqi", "Cyno", "Beidou", "Diona",
    "Yumemizuki Mizuki",
})
HEXEREI_CHARACTERS = frozenset({
    "Albedo", "Klee", "Durin", "Venti", "Fischl", "Razor", "Sucrose", "Mona",
    "Varka", "Nicole", "Prune",
})
KIT_UNLOCK_KEYS = ("witchs_revelation", "hexerei")

# GO's character keys are PascalCase full names; roster.json uses the display
# name. Only the cases where stripping spaces is not enough.
GO_KEY_ALIASES = {
    "Kazuha": "KaedeharaKazuha",
    "Kuki Shinobu": "KukiShinobu",
    "Yae Miko": "YaeMiko",
    "Raiden Shogun": "RaidenShogun",
    "Shikanoin Heizou": "ShikanoinHeizou",
    "Kamisato Ayaka": "KamisatoAyaka",
    "Kamisato Ayato": "KamisatoAyato",
    "Sangonomiya Kokomi": "SangonomiyaKokomi",
    "Kujou Sara": "KujouSara",
    "Arataki Itto": "AratakiItto",
    "Yun Jin": "YunJin",
    "Hu Tao": "HuTao",
    "Yumemizuki Mizuki": "YumemizukiMizuki",
    "Traveler": "TravelerAnemo",
}


def default_go_key(name: str) -> str:
    return GO_KEY_ALIASES.get(name, name.replace(" ", "").replace("-", ""))


@dataclass
class ArtifactPiece:
    slot: str                       # one of archetypes.SLOTS
    set_key: str                    # GO setKey, e.g. "GoldenTroupe"
    level: int
    main: str                       # GO mainStatKey, e.g. "critDMG_"
    substats: dict[str, float] = field(default_factory=dict)
    rarity: int = 5

    def to_json(self) -> dict:
        return {"slot": self.slot, "set": self.set_key, "level": self.level,
                "rarity": self.rarity, "main": self.main,
                "substats": {k: self.substats[k] for k in sorted(self.substats)}}

    @staticmethod
    def from_json(raw: dict) -> "ArtifactPiece":
        return ArtifactPiece(
            slot=raw["slot"], set_key=raw["set"], level=int(raw["level"]),
            main=raw["main"], rarity=int(raw.get("rarity", 5)),
            substats={k: float(v) for k, v in raw.get("substats", {}).items()})


@dataclass
class WeaponInfo:
    """`quality` is the existing roster.json weapon_quality scale (0.4 ~ a
    levelled 3-star, 0.7 ~ a good 4-star, 1.0 ~ a signature 5-star) and stays
    HAND-MAINTAINED. tools/import_good.py deliberately does not touch it -- the
    real GO export has 48 of 51 characters holding starter white weapons, so
    importing weapon data would overwrite good hand values with placeholders."""
    name: str = ""
    refinement: int = 1
    level: int = 90
    quality: float = 0.7

    def to_json(self) -> dict:
        return {"name": self.name, "refinement": self.refinement,
                "level": self.level, "quality": self.quality}

    @staticmethod
    def from_json(raw: dict | None) -> "WeaponInfo":
        raw = raw or {}
        return WeaponInfo(name=raw.get("name", ""),
                          refinement=int(raw.get("refinement", 1)),
                          level=int(raw.get("level", 90)),
                          quality=float(raw.get("quality", 0.7)))


@dataclass
class OwnedCharacter:
    name: str
    element: str
    rarity: int
    role: str
    weapon_type: str = ""
    go_key: str = ""

    owned: bool = True
    is_trial: bool = False
    is_support_cast: bool = False

    level: int = 90
    constellation: int = 0
    talents: dict[str, int] = field(
        default_factory=lambda: {"auto": 8, "skill": 8, "burst": 8})
    # roster.json stored a single float `talent_avg` (e.g. 9.5, 6.7) rather
    # than three integer talent levels, and those fractions cannot be recovered
    # from any triple of ints. Migration parks the exact old value here so the
    # regenerated roster.json is semantically identical to the hand-written one;
    # once real per-talent levels are entered, clear this and `talents` wins.
    talent_avg_override: float | None = None
    weapon: WeaponInfo = field(default_factory=WeaponInfo)

    kit_quality: float = 1.0
    kit_unlocks: dict[str, bool] = field(
        default_factory=lambda: {k: False for k in KIT_UNLOCK_KEYS})

    archetype: str = "atk_support"
    archetype_reviewed: bool = False
    er_requirement: float | None = None      # None -> the archetype's default
    preferred_sets: list[str] = field(default_factory=list)
    # Everything contributing CR/CD/ER that is NOT an artifact: the 5%/50% base,
    # the ascension stat, the weapon's secondary stat, kit passives. GOOD
    # carries none of this (no ascension stat, and its weapon data is unusable
    # here), so it is hand-entered -- the least automatable input in the
    # pipeline. See docs/strength_model.md.
    nonartifact_crit: dict[str, float] = field(
        default_factory=lambda: {"cr": 0.05, "cd": 0.50})
    nonartifact_er: float = 1.0              # 1.0 == 100% ER, the game's floor

    artifacts: list[ArtifactPiece] | None = None
    # The pre-calculator hand values, preserved verbatim by migration so nothing
    # is lost and no artifact data has to be invented. Used when `artifacts` is
    # absent, and kept as an audit trail (and a one-flag revert) even after it
    # is populated.
    unconverted: dict | None = None

    tags: list[str] = field(default_factory=list)
    buff_elements: list[str] = field(default_factory=list)

    # Keys this dataclass does not model -- "_"-prefixed hand comments, and
    # anything a future schema adds -- carried through verbatim so a load/dump
    # round trip is lossless. Six characters in the real file carry a "_comment"
    # explaining a judgement call about their kit_quality or archetype, and
    # dropping those on the first save from the editor would quietly delete the
    # reasoning behind exactly the fields nothing can re-derive.
    extra: dict = field(default_factory=dict)

    @property
    def talent_avg(self) -> float:
        if self.talent_avg_override is not None:
            return self.talent_avg_override
        vals = [self.talents[k] for k in ("auto", "skill", "burst") if k in self.talents]
        return sum(vals) / len(vals) if vals else 0.0

    @property
    def has_artifacts(self) -> bool:
        return bool(self.artifacts)

    def effective_er_requirement(self) -> float:
        if self.er_requirement is not None:
            return self.er_requirement
        arch = ARCHETYPES.get(self.archetype)
        return arch.er_requirement if arch else 1.0

    def to_json(self) -> dict:
        # Extras first: the only ones in the real file are "_comment", and they
        # sit at the top of their character there. Emitting them in a fixed
        # place is what keeps the round trip byte-stable, not just semantic.
        out = {k: self.extra[k] for k in self.extra}
        out.update({
            "name": self.name, "go_key": self.go_key,
            "element": self.element, "rarity": self.rarity, "role": self.role,
            "weapon_type": self.weapon_type,
            "owned": self.owned, "is_trial": self.is_trial,
            "is_support_cast": self.is_support_cast,
            "level": self.level, "constellation": self.constellation,
            "talents": {k: self.talents[k] for k in ("auto", "skill", "burst")
                        if k in self.talents},
            "talent_avg_override": self.talent_avg_override,
            "weapon": self.weapon.to_json(),
            "kit_quality": self.kit_quality,
            "kit_unlocks": {k: bool(self.kit_unlocks.get(k, False))
                            for k in KIT_UNLOCK_KEYS},
            "archetype": self.archetype,
            "archetype_reviewed": self.archetype_reviewed,
            "er_requirement": self.er_requirement,
            "preferred_sets": list(self.preferred_sets),
            "nonartifact_crit": {"cr": self.nonartifact_crit.get("cr", 0.05),
                                 "cd": self.nonartifact_crit.get("cd", 0.50)},
            "nonartifact_er": self.nonartifact_er,
            "artifacts": ([p.to_json() for p in
                           sorted(self.artifacts, key=lambda p: SLOTS.index(p.slot))]
                          if self.artifacts else None),
            "unconverted": self.unconverted,
            "tags": list(self.tags),
            "buff_elements": list(self.buff_elements),
        })
        return out

    _KNOWN_KEYS = frozenset({
        "name", "go_key", "element", "rarity", "role", "weapon_type", "owned",
        "is_trial", "is_support_cast", "level", "constellation", "talents",
        "talent_avg_override", "weapon", "kit_quality", "kit_unlocks",
        "archetype", "archetype_reviewed", "er_requirement", "preferred_sets",
        "nonartifact_crit", "nonartifact_er", "artifacts", "unconverted",
        "tags", "buff_elements",
    })

    @staticmethod
    def from_json(raw: dict) -> "OwnedCharacter":
        extra = {k: v for k, v in raw.items()
                 if k not in OwnedCharacter._KNOWN_KEYS}
        raw = {k: v for k, v in raw.items() if not k.startswith("_")}
        arts = raw.get("artifacts")
        name = raw["name"]
        return OwnedCharacter(
            name=name,
            element=raw["element"], rarity=int(raw.get("rarity", 5)),
            role=raw["role"], weapon_type=raw.get("weapon_type", ""),
            go_key=raw.get("go_key") or default_go_key(name),
            owned=bool(raw.get("owned", True)),
            is_trial=bool(raw.get("is_trial", False)),
            is_support_cast=bool(raw.get("is_support_cast", False)),
            level=int(raw.get("level", 90)),
            constellation=int(raw.get("constellation", 0)),
            talents={k: int(v) for k, v in
                     (raw.get("talents") or {"auto": 8, "skill": 8, "burst": 8}).items()},
            talent_avg_override=(None if raw.get("talent_avg_override") is None
                                 else float(raw["talent_avg_override"])),
            weapon=WeaponInfo.from_json(raw.get("weapon")),
            kit_quality=float(raw.get("kit_quality", 1.0)),
            kit_unlocks={k: bool((raw.get("kit_unlocks") or {}).get(k, False))
                         for k in KIT_UNLOCK_KEYS},
            archetype=raw.get("archetype", "atk_support"),
            archetype_reviewed=bool(raw.get("archetype_reviewed", False)),
            er_requirement=(None if raw.get("er_requirement") is None
                            else float(raw["er_requirement"])),
            preferred_sets=list(raw.get("preferred_sets") or []),
            nonartifact_crit={"cr": float((raw.get("nonartifact_crit") or {}).get("cr", 0.05)),
                              "cd": float((raw.get("nonartifact_crit") or {}).get("cd", 0.50))},
            nonartifact_er=float(raw.get("nonartifact_er", 1.0)),
            artifacts=([ArtifactPiece.from_json(a) for a in arts] if arts else None),
            unconverted=raw.get("unconverted"),
            tags=list(raw.get("tags") or []),
            buff_elements=list(raw.get("buff_elements") or []),
            extra=extra,
        )


# ---------------------------------------------------------------------------
# Load / save
# ---------------------------------------------------------------------------

def load_characters(path: str | Path = DEFAULT_PATH) -> list[OwnedCharacter]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    version = raw.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ValueError(
            f"{path}: schema_version {version!r}, this code speaks "
            f"{SCHEMA_VERSION}. Migrate the file rather than loading it blind.")
    return [OwnedCharacter.from_json(c) for c in raw["characters"]]


DEFAULT_FILE_COMMENT = (
    "The ACCOUNT: every character owned, with artifacts, kit quality and "
    "unlock state. tools/build_roster.py turns this into data/roster.json "
    "(the season-eligible subset). Hand-editable; keys starting with _ are "
    "comments and are ignored by every loader.")


def characters_json_text(chars: list[OwnedCharacter], comment: str = "") -> str:
    """The single serialiser. ui/character_schema.py writes through this rather
    than formatting its own JSON, so the editor and `python -m tools.import_good`
    cannot drift into producing two different spellings of the same file."""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "_comment": comment or DEFAULT_FILE_COMMENT,
        "characters": [c.to_json() for c in sorted(chars, key=lambda c: c.name)],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def dump_characters(chars: list[OwnedCharacter], path: str | Path,
                    comment: str = "") -> None:
    """Stable output: characters in name order, keys in a fixed order, so a
    re-import produces a reviewable diff rather than a reshuffle."""
    Path(path).write_text(characters_json_text(chars, comment), encoding="utf-8")
