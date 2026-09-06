# The offline strength model

How `data/characters.json` becomes `data/roster.json`. Written 2026-09-06
(Task G). Every number here is an **ESTIMATE**, in the same spirit as
`data/season.json`'s hand-calibrated enemy stats — but unlike a hand-assigned
`build_rv`, these are *reproducible*: `python -m tools.build_roster --explain
<name>` prints the whole derivation for any character.

```
data/characters.json   the ACCOUNT -- artifacts, kit quality, unlock state
        │  tools/import_good.py     <- Genshin Optimizer GOOD export (artifacts only)
        │  tools/build_roster.py    validate -> season-filter -> derive
        ▼
data/roster.json       the SEASON-ELIGIBLE SUBSET, in the schema engine.py reads
        ▼
engine.py / policies.py / simulate.py
```

**Why this does not violate Invariant 7.** That invariant forbids per-substat
simulation in the *fight model*, which runs millions of times per batch.
Everything in `tools/` runs once per edit, offline, and its only output is the
same five coarse fields `engine.py` has always read. `engine.py` never imports
`tools/` and never reads `characters.json`.

---

## `kit_quality` — the one new `Character` field

Kits are not equal, release order correlates with power only imperfectly, and
some older 5-stars (Arlecchino, Neuvillette) are still top-tier while others
have aged badly. Nothing in the existing schema could express that:
`weapon_quality` is the weapon, `talent_avg` is talents, `build_rv` /
`main_stat_weight` / `set_quality` / `crit_value` are artifacts, and
`rarity` + `constellation` are Invariant 9. So one field was added.

Applied as a multiplier in **both** `char_offense` and `char_sustain` — unlike
rarity/constellation, which Invariant 9 keeps offense-only. A kit can be dated
at healing just as it can at damage, and a healer's `ROLE_OFFENSE_WEIGHT` of
0.05 would have made an offense-only version unable to say so.

### The scale (1.0-centred, ESTIMATE)

| Value | Meaning |
|---|---|
| 1.30 | Defines the meta at its role right now |
| 1.15 | Very strong; still top-tier years after release |
| **1.00** | **Reference point — a solid, contemporary kit *for its rarity*** |
| 0.85 | Dated but still fielded |
| 0.70 | Aged badly; outclassed in its own niche |
| 0.55 | Floor — essentially a body |

Validation rejects anything outside 0.5–1.5 rather than clipping silently.

### Avoiding double-counting with `RARITY_OFFENSE_MULT`

**`RARITY_OFFENSE_MULT` (`{5: 1.0, 4: 0.80}`) owns the entire rarity baseline.
`kit_quality` expresses kit quality *within* a rarity tier and must never
re-encode "5-stars hit harder."**

So a top-tier 4-star and a top-tier 5-star both sit near 1.25, and the 0.80
multiplier stays the only thing separating them. Concretely: Fischl at
`kit_quality 1.25 × rarity 0.80 = 1.00` effective, against Mona at
`0.70 × 1.00 = 0.70` — a great 4-star kit beating a dated 5-star one, which is
the intended behaviour. If `kit_quality` also encoded rarity, that 4-star would
be multiplied down twice.

---

## The five derivations

### `build_rv` — weighted roll value

```
RV(substat)  = value / MAX_SUBSTAT_ROLL_5STAR[key]      # 1.0 = one perfect roll
weighted     = Σ over all equipped pieces, all substats:  RV × archetype_weight
build_rv     = clip(weighted / benchmark, 0.3, 1.3)     # Invariant 7's clip
```

`MAX_SUBSTAT_ROLL_5STAR` is real game data (CR 3.89, CD 7.77, EM 23.31, ER 6.48,
ATK%/HP% 5.83, DEF% 7.29, flat HP 298.75, flat ATK 19.45, flat DEF 23.15).
Substats with an empty `key` (unrolled slots on a +0 piece — 124 of them in the
current export) are skipped as absence, not as a stat worth zero.

**Anti-double-counting:** whenever a character also gets a `crit_value`
(i.e. `role in ("dps", "subdps")`, the only roles `char_offense` reads it for),
crit substats are **excluded** here. Otherwise crit would reach `char_offense`
twice — once through `artifact_f`, once through `crit_f`.

**Two benchmarks, not one.** Excluding crit removes roughly half a build's
weighted rolls, so the crit-excluded and crit-included paths are on different
scales. Measured across this account's 22 real builds: median weighted rolls
**6.8 excluding crit**, **13.1 including it**. Hence
`BENCHMARK_RV_EXCL_CRIT = 7.0`, `BENCHMARK_RV_INCL_CRIT = 13.0`.

> Using a single benchmark was a real bug, caught by the round-trip comparison:
> Ororon and Qiqi (`atk_support`, crit *included* because they are not
> dps/subdps) scored a 15.25 median against the same benchmark as Aino and
> Xingqiu (`atk_support`, crit *excluded*) at 7.02 — so the first pair pinned at
> the 1.3 clip and the second sat near 0.8, purely from which side of the crit
> rule their `role` happened to land on.

The benchmarks are deliberately uniform across archetypes. With only 1–3 real
builds behind most archetypes, per-archetype values would be fitting noise — and
calibrating until everyone scores 1.0 would erase the signal `build_rv` exists
to carry.

A character missing artifact slots is penalised automatically: absent pieces
contribute nothing to the sum. No separate penalty constant.

### `crit_value` — the non-linear one

```
crit_value = 1 + min(CR, 1.0) × CD          # None outside dps/subdps
CR, CD     = artifact mains + artifact substats + nonartifact_crit
```

Matches `Character.crit_value`'s own documentation and `CRIT_VALUE_BASELINE =
2.0` (a 70/140 build lands at 1.98). Capping CR at 1.0 matters — overcapped crit
rate is wasted in game and is wasted here.

**Note the floor: this expression cannot return less than 1.0.** Any hand value
below 1.0 was never on this scale.

`nonartifact_crit` (base 5%/50%, plus the ascension stat, plus the weapon's
secondary stat, plus passives) is **hand-entered** — GOOD carries no ascension
stat, and this account's export has 48 of 51 characters holding starter white
weapons. This is the one genuinely manual input in the pipeline.

### `er_ok` — a breakpoint, never a slope

```
er_ok = total_ER >= er_requirement          # per character, else per archetype
```

Archetype defaults: on-field carry 1.10, EM driver / HP scaler 1.50, ATK support
/ battery 1.60, DEF scaler 1.40.

**Without `nonartifact_er`, this is derivable in one direction only.** A large
share of real ER comes from the weapon, and the export's weapons are
placeholders (re-confirmed 2026-09-06 by reading the export's top-level
`weapons` array directly — see below), so an artifact-only total is a floor
rather than an estimate. Deriving `False` from it anyway produced **17
confident, wrong `False`s** in the first round-trip comparison — a breakpoint
boolean flipped the wrong way is worse than no answer, because `engine.py` turns
it straight into a flat `ER_FAIL_OFFENSE_MULT`.

But a floor is still evidence, in one direction. Every missing term — weapon
secondary stat, kit passive — can only *add* ER; none subtracts. So:

| artifact-only total | verdict |
|---|---|
| ≥ requirement | **`True`, derived.** No weapon could make this false. |
| < requirement | **declines.** The missing weapon could close the gap. |

On the current account that settles 6 of 22 characters with artifacts
(Clorinde, Fischl, Ganyu, Sandrone, Xingqiu, Yae Miko) with no new input at all.
The rest decline, and a declined field falls back visibly — see *What a declined
derivation writes* below.

### `main_stat_weight` — archetype fit

```
main_stat_weight = mean over {sands, goblet, circlet} of the archetype's table
                   1.0 ideal | 0.6 acceptable | 0.2 off | 0.0 slot missing
```

Flower and plume are excluded: their mains are fixed (flat HP, flat ATK), so
scoring them would add a constant to every character and say nothing.

### `set_quality` — set coherence

| Condition | Value |
|---|---|
| 4pc of a set in `preferred_sets` | 1.00 |
| Two 2pcs, both in `preferred_sets` | 0.85 |
| One 2pc in `preferred_sets` + off-set filler | 0.78 |
| Nothing from `preferred_sets` | 0.70 |

Matches the scale documented on `Character.set_quality`, with one extra rung for
the common half-right case. `preferred_sets` is the user's judgement (like
`kit_quality`) — which set is right depends on the kit, and inventing it would
make this field self-fulfilling.

**An empty `preferred_sets` used to score the 0.70 floor, and that conflated two
different situations** (fixed 2026-09-06). It also contradicted the `er_ok`
decision one section up, where missing input declines rather than defaults:

| Equipped pieces, with no `preferred_sets` | verdict |
|---|---|
| Nothing reaches 2 pieces of any one set | **0.70, derived.** No choice of preferred sets could score higher, so this is a real off-set measurement. |
| A 4pc, or two 2pcs, is equipped | **declines.** 0.70 here would be a penalty for an unfilled config field, not for a bad build. |

The declined case reports its **ceiling** — what the best possible choice of
`preferred_sets` would have scored — so the doubt has a size rather than just a
flag. On the current account, 8 of the 9 characters with artifacts and no stated
preference decline (ceilings 0.78–0.85); only Layla, wearing one piece total,
genuinely derives the floor.

### What a declined derivation writes

`roster.json` has no third state — `engine.py` reads a `bool` and a `float` — so
a declined field still has to write *something*, and the choice is consequential
enough to be written down rather than left to whoever reads the code next.
The options and the decision (`tools/build_roster.FIELD_SOURCES`):

| Option | Why not |
|---|---|
| Default `True` / `1.0` | Every unknown gets a free pass; a real ER problem never surfaces. |
| Default `False` / `0.7` | Halves offense, or docks it 30%, for characters that may be fine. This is the option that already misfired — the 17 wrong `False`s. |
| **Carry the `unconverted` hand value** | **Chosen.** It is the user's own assertion about a character they built, and it is exactly what the roster held before the calculator existed — so adopting a derived roster cannot silently move a field the calculator did not actually derive. |
| Refuse to write the character | Safest and unusable: it drops them out of the roster entirely. |

The permissive default is still what happens when there is **no** hand value —
a character added after the migration, with no `unconverted` block. That case is
labelled `assumed` rather than `hand`, because it is the one place a free pass
genuinely is being handed out, and it must not read the same as a value someone
stood behind.

Every declined field is reported in three places, deliberately: the build's
`field provenance` block (`python -m tools.build_roster`), a `source` column in
`python -m tools.compare_roster`, and — on the value itself, not just in a
footnote — the character editor's "What the simulator consumes" panel.
`test_anchors.calculator_declines_rather_than_defaults_ok` pins all of it.

### What the GO export can and cannot supply

Re-measured 2026-09-06 rather than remembered, because the shape of the failure
matters: an importer that *failed to find* the weapons would look identical to
an account that really holds starter whites.

GOOD stores weapons in a **top-level `weapons` array**, each entry carrying a
`location` naming its holder — the same shape as `artifacts`, not a field nested
in each character. `tools.import_good.classify_weapons` reads that array and
reports what is in it, so this is a measurement the module can re-take.

What it found: 51 equipped weapons, of which **48 are starter whites at a
uniform Lv70 / ascension 4 / R1**, and 3 are real (Arlecchino
`CrimsonMoonsSemblance`, Kazuha `FreedomSworn`, Bennett `AquilaFavonia`). The
uniformity is the tell — nobody levels thirty Waster Greatswords to the same 70.
So the block is bulk-defaulted, and `--import-weapons` stays off by default.

And the part that matters here: **a GOOD weapon entry carries no substat key and
no substat value at all** — only `key`, `level`, `ascension`, `refinement`.
Turning `FreedomSworn` into "+198 EM" needs a weapon stat table that Genshin
Optimizer ships in its own code and not in its export. So the weapon's CR/CD/ER
contribution is unavailable by import at *any* setting, even for the three real
weapons. It has to be hand-entered as `nonartifact_crit` / `nonartifact_er`, or
a weapon stat table has to be built and `weapon.name` filled in.

---

## `archetype` is a separate field from `role`, on purpose

`role` is what a character does for the *team* (`ROLE_OFFENSE_WEIGHT` /
`ROLE_SUSTAIN_WEIGHT`). `archetype` is what their *artifacts* should say. Those
genuinely come apart, and guessing one from the other is wrong for a meaningful
slice of any real roster:

- Furina — `subdps`, built `hp_scaler`
- Kuki Shinobu — `healer`, built `em_driver`
- Qiqi — `healer`, built `atk_support` (her healing scales off ATK)
- Neuvillette — `dps`, built `hp_scaler`

The last one was caught by the round-trip comparison rather than assumed: with
`crit_dps` assigned, his real and correct HP% sands and HP% circlet scored
0.2 each, dragging `main_stat_weight` to 0.467.

---

## Kit unlocks (verified 2026-09-06, NOT season-scoped)

Both are **permanent, per-character, account-level unlocks from game updates**,
gated behind a quest — not per-season Theatre buffs. So a season change does not
invalidate them, and they need no season-scoped storage.

| | Unlock | Effect |
|---|---|---|
| **Witch's Revelation** (6.7 / Luna VIII) | Own at Lv70+, finish the character's Barbeloth quest | Always on once unlocked; mostly a self-buff. Folded into `kit_quality`. |
| **Hexerei: Secret Rite** (6.2 / Luna III) | "Witch's Homework" quest per character | Unlock is permanent, but the effect needs **2+ Hexerei characters in the party** — a team-composition gate, so it lives in `engine.py` as `HEXEREI_TAG` / `HEXEREI_PAIR_BONUS`. |

`build_roster` emits the `hexerei` tag **only** when `kit_unlocks.hexerei` is
true, so the engine rule is inert until the quests are actually done.

Affected characters currently in the roster: Fischl, Mona (Hexerei); Yae Miko,
Qiqi, Beidou, Diona (Witch's Revelation).

**Known limitation:** Qiqi's Witch's Revelation is *team-wide*
(+50% Superconduct/Stellar-Conduct reaction DMG) and Superconduct/Stellar-Conduct
is one of this season's three reaction pairs. That does not fold into a
per-character `kit_quality` multiplier. It is recorded as an unlock but not
modelled.

---

## Provenance of the calibration

Everything above was calibrated against one real Genshin Optimizer export
(GOOD v3, `dbVersion` 26, 51 characters / 434 artifacts, 2026-09-05), of which
22 roster characters had equipped artifacts and 18 had full 5-piece sets.

**Only artifacts are imported.** The export's character and weapon blocks are
bulk-defaulted and carry no information: 48 of 51 characters hold starter white
weapons, talents are uniformly 9/9/9, levels uniformly 90 and constellations
uniformly 0 — while the hand roster has Diona 60, Beidou 60, Xingqiu 80,
Xingqiu C6, Fischl C6, Yae Miko C1. The disagreement runs in exactly the
"everything is at its default" direction, which is the tell.

Re-measure with `python -m tools.compare_roster` if the account changes shape
substantially.
