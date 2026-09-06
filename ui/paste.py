"""Parse a block pasted from the wiki into opponent rows.

Wiki enemy lineups come in a lot of near-identical shapes ("Ruin Grader Lv. 85
x2", "Hydro Mimic (Lv 90) 7", tab-separated table cells), so this is a tolerant
line scanner rather than a grammar. It never guesses silently: every line comes
back with what was recognised, what was left over, and a note for anything the
simulator cannot express in the units the wiki uses.

That last part is the whole reason this returns notes instead of just numbers.
The wiki publishes per-enemy HP at a level, or no HP at all; `Opponent.total_hp`
is the SUMMED nominal HP of the whole wave in millions, which CLAUDE.md flags as
a hand-calibrated estimate precisely because the game never published it in
these units. A parser that quietly wrote a plausible-looking number there would
be manufacturing calibration data.
"""

from __future__ import annotations

import re

# "Lv. 85", "Lv85", "Level 90", "LV.100"
_LEVEL = re.compile(r"\b(?:lv|level)\b\.?\s*(\d{1,3})\b", re.I)
# "x2", "×2", "*2" -- and the reversed "2x"
_COUNT_AFTER = re.compile(r"[x×*]\s*(\d{1,3})\b", re.I)
_COUNT_BEFORE = re.compile(r"\b(\d{1,3})\s*[x×]", re.I)
# "4.5M", "4.5 million", "1,234,567 HP"
_HP_MILLIONS = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:m\b|mil\b|million\b)", re.I)
_HP_LABELLED = re.compile(r"\b(\d[\d,]{2,})\s*hp\b", re.I)
_HP_BARE_BIG = re.compile(r"\b(\d[\d,]{4,})\b")
_ANY_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_STRIP_EDGES = re.compile(r"^[\s\-|,;:/()\[\]–—]+|[\s\-|,;:/()\[\]–—]+$")

# A raw HP figure below this is far more likely to be a stray number (a wave
# count, a percentage, a year) than an enemy's HP pool.
_MIN_RAW_HP = 10_000


def _cut(text: str, match: re.Match) -> str:
    return text[:match.start()] + " " + text[match.end():]


def parse_line(line: str) -> dict:
    """One wiki line -> {name, enemy_level, enemy_count, total_hp, notes, raw}.

    Any field that could not be read comes back as None rather than a default,
    so the caller can tell "the wiki said 1" from "the wiki said nothing".
    """
    raw = line
    text = line.strip()
    notes: list[str] = []
    level = count = hp = None

    m = _LEVEL.search(text)
    if m:
        level = int(m.group(1))
        text = _cut(text, m)

    m = _HP_MILLIONS.search(text)
    if m:
        hp = float(m.group(1))
        text = _cut(text, m)
    else:
        m = _HP_LABELLED.search(text) or _HP_BARE_BIG.search(text)
        if m:
            raw_hp = float(m.group(1).replace(",", ""))
            if raw_hp >= _MIN_RAW_HP:
                hp = raw_hp / 1_000_000
                notes.append(f"read {int(raw_hp):,} as raw HP and converted it to "
                             f"{hp:.3g} million ({'labelled' if 'hp' in m.group(0).lower() else 'unlabelled'}); "
                             f"total_hp is the summed wave HP in millions.")
                text = _cut(text, m)

    m = _COUNT_AFTER.search(text) or _COUNT_BEFORE.search(text)
    if m:
        count = int(m.group(1))
        text = _cut(text, m)

    name = _STRIP_EDGES.sub("", re.sub(r"\s{2,}", " ", text.replace("\t", " "))).strip()
    leftover = sorted(set(_ANY_NUMBER.findall(name)))
    if leftover:
        notes.append(f"the name still contains number(s) {', '.join(leftover)} that were "
                     f"not recognised as a level, count or HP -- check this row.")
    if not name:
        notes.append("no name text on this line.")
    return {"raw": raw, "name": name, "enemy_level": level, "enemy_count": count,
            "total_hp": hp, "notes": notes}


def parse_block(text: str, mode: str = "one") -> dict:
    """Parse a pasted block.

    mode="one"   -- the block describes ONE battle card (one pool entry): a
                    lineup of several enemy types fought together. Counts and HP
                    are summed, the level is the highest seen.
    mode="each"  -- each line is its own pool entry (an act offering several
                    alternative battle cards).

    Returns {"lines": [...per-line parse...], "opponents": [...],
             "notes": [...block-level notes...]}.
    """
    lines = [parse_line(ln) for ln in text.splitlines() if ln.strip()]
    notes: list[str] = []
    if not lines:
        return {"lines": [], "opponents": [], "notes": ["nothing to parse."]}

    if mode == "each":
        opponents = [_opponent(p, [p]) for p in lines]
    else:
        opponents = [_opponent(_merged(lines, notes), lines)]

    if not any(p["total_hp"] is not None for p in lines):
        notes.append("No HP found. The wiki does not publish enemy HP in the units "
                     "this simulator uses (summed wave HP in millions), so total_hp "
                     "stays a hand-calibrated estimate -- set it with the live roster "
                     "preview rather than from the wiki.")
    if not any(p["enemy_level"] is not None for p in lines):
        notes.append("No enemy level found; each opponent keeps its current level.")
    return {"lines": lines, "opponents": opponents, "notes": notes}


def _merged(parsed: list[dict], notes: list[str]) -> dict:
    levels = [p["enemy_level"] for p in parsed if p["enemy_level"] is not None]
    counts = [p["enemy_count"] for p in parsed if p["enemy_count"] is not None]
    hps = [p["total_hp"] for p in parsed if p["total_hp"] is not None]
    names = [p["name"] for p in parsed if p["name"]]

    if len(set(levels)) > 1:
        notes.append(f"lines list different levels ({', '.join(str(l) for l in sorted(set(levels)))}); "
                     f"used the highest, since one Opponent carries a single enemy_level.")
    if hps and len(hps) < len(parsed):
        notes.append(f"only {len(hps)} of {len(parsed)} lines had HP, so the summed "
                     f"total_hp covers part of the wave only.")
    missing_counts = len(parsed) - len(counts)
    if missing_counts:
        notes.append(f"{missing_counts} line(s) had no explicit count; each was counted as 1.")

    display = " & ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")
    return {"name": display,
            "enemy_level": max(levels) if levels else None,
            "enemy_count": sum(counts) + missing_counts if (counts or missing_counts) else None,
            "total_hp": sum(hps) if hps else None,
            "notes": []}


def _opponent(merged: dict, sources: list[dict]) -> dict:
    """Editor-shaped opponent row. Fields the paste could not supply are left
    out entirely rather than defaulted, so the UI keeps whatever is already
    there instead of silently overwriting it with a guess."""
    out = {"name": merged["name"], "objective": "dps", "tags": [], "weight": 1.0}
    for key in ("enemy_level", "enemy_count", "total_hp"):
        if merged.get(key) is not None:
            out[key] = merged[key]
    out["_notes"] = [n for p in sources for n in p["notes"]]
    return out
