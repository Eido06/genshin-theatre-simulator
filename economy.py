"""Between-act shop phase: draw event cards, resolve Mystery Caches, apply
purchases.

Companion to policies.py's EconomyPolicy -- this module is the mechanical
side (what a panel looks like, what a card resolves to), while EconomyPolicy
decides what to buy. Mirrors the split between simulate.py's fight-resolution
mechanics and the TeamPolicy/OpponentPolicy strategy objects that decide
within them.

"Battle cards" (choosing which of an act's possible opponents to fight) are
NOT part of this module -- that's the pre-existing Opponent pool +
OpponentPolicy machinery. This module only covers the Fantasia Flower shop.
"""

from __future__ import annotations

import random

from engine import ScoreCache, reaction_display_name, season_reaction_pairs
from models import (Act, BoonOption, Character, EconomyConfig, EconomyEvent,
                    EconomyState, EventSlot, MysteryOutcome, Season)
from policies import EconomyPolicy, RecruitPolicy, TeamPolicy

# Defensive cap on the draw -> pick -> refresh loop (round 3, P9): the real
# mechanic is a panel of 4 cards, pick at most one, and picking ANY card --
# including the free Mystery Cache -- redraws a fresh panel. The free cache
# costs no flowers, so nothing about flower budget naturally bounds how many
# times a policy could in principle keep picking. Round 4 (R2): confirmed by
# the user -- chaining several picks (including several Mystery Caches) in
# one break is legitimate real-game behaviour, not something to cap, so this
# stays purely a defensive safety valve against a pathological RNG streak or
# a policy that never stops, not a real game rule -- see the "hit
# MAX_PANEL_ROUNDS" log line in run_shop_phase, which fires (and should stay
# rare) if it ever actually trips.
MAX_PANEL_ROUNDS = 20

def _any_boon_upgradable(econ: EconomyConfig, season: Season, state: EconomyState) -> bool:
    """Round 4 (R8): there is no generic-buff boon card -- a boon is always a
    specific reaction upgrade -- so once every reaction the season offers is
    at reaction_max_level, there is nothing left for a boon card to be. Used
    to stop drawing the "boon" kind entirely at that point, rather than
    drawing an unpurchasable card."""
    return any(state.reaction_levels.get(pair, 0) < econ.reaction_max_level
              for pair in season_reaction_pairs(season))


def _draw_boon_options(rng: random.Random, econ: EconomyConfig, season: Season,
                       state: EconomyState, n: int) -> tuple[BoonOption, ...]:
    pool: list[BoonOption] = []
    for pair in season_reaction_pairs(season):
        level = state.reaction_levels.get(pair, 0)
        if level < econ.reaction_max_level:
            name = reaction_display_name(pair)
            pool.append(BoonOption(label=f"{name} Blessing -> Lv.{level + 1}",
                                   reaction_pair=pair, reaction_level_after=level + 1))
    if not pool:
        return ()
    return tuple(rng.sample(pool, min(n, len(pool))))


def draw_event_slot(rng: random.Random, econ: EconomyConfig, season: Season,
                    state: EconomyState, unrecruited: list[Character],
                    exclude: frozenset[str] = frozenset()) -> EventSlot:
    """Draw one shop-panel card. `unrecruited` must stay in its existing
    stable (sorted-by-name) order for CRN -- rng.sample over it is what
    actually introduces the randomness, not the ordering.

    `exclude` holds character names already offered by a sibling slot drawn
    for the same panel, so two recruit-kind slots can never both offer (and
    then both try to recruit) the same character.
    """
    kinds = list(econ.event_type_weights)
    weights = [econ.event_type_weights[k] for k in kinds]
    if not _any_boon_upgradable(econ, season, state):
        # round 4 (R8): every reaction is already at reaction_max_level --
        # there's no generic-buff boon to fall back to, so a "boon" card
        # would be an empty, unpurchasable draw. Stop offering the kind at
        # all rather than showing a dead card -- the remaining kinds pick up
        # its weight share (rng.choices normalizes weights automatically).
        kept = [(k, w) for k, w in zip(kinds, weights) if k != "boon"]
        kinds, weights = [k for k, _ in kept], [w for _, w in kept]
    kind = rng.choices(kinds, weights=weights, k=1)[0]

    bonus = state.bonus_offers
    state.bonus_offers = 0

    if kind == "recruit_broad":
        pool = [c for c in unrecruited if c.name not in exclude]
        n = min(econ.companion_broad_offer_count + bonus, len(pool))
        options = tuple(rng.sample(pool, n)) if n > 0 else ()
        return EventSlot(kind=kind, cost=econ.cost_recruit_broad, recruit_options=options)

    if kind == "recruit_elemental":
        element = rng.choice(season.elements) if season.elements else None
        pool = ([c for c in unrecruited if c.element == element and c.name not in exclude]
               if element else [])
        n = min(econ.companion_elemental_offer_count + bonus, len(pool))
        options = tuple(rng.sample(pool, n)) if n > 0 else ()
        return EventSlot(kind=kind, cost=econ.cost_recruit_elemental, recruit_options=options)

    if kind == "boon":
        options = _draw_boon_options(rng, econ, season, state, econ.boon_offer_count + bonus)
        return EventSlot(kind=kind, cost=econ.cost_boon, boon_options=options)

    if kind == "mystery_rare":
        return EventSlot(kind=kind, cost=econ.cost_rare_mystery)

    return EventSlot(kind="mystery_free", cost=0)


def resolve_mystery(rng: random.Random, outcomes: list[MysteryOutcome], state: EconomyState,
                    active: list[Character], vigor: dict[str, int], vigor_max: int,
                    unrecruited: list[Character]) -> str:
    """Resolve a Mystery Cache to a single outcome (per the user's explicit
    simplification -- no 2-choice pick, free or rare alike) and apply it."""
    if not outcomes:
        return "mystery cache: nothing"
    outcome = rng.choices(outcomes, weights=[max(0.0, o.weight) for o in outcomes], k=1)[0]
    amt = int(outcome.amount)

    if outcome.kind == "flowers":
        state.flowers += amt
        return f"mystery cache: +{amt} Flowers"
    if outcome.kind == "vigor_restore":
        eligible = sorted((c for c in active if not c.is_support_cast and vigor[c.name] < vigor_max),
                          key=lambda c: vigor[c.name])
        restored = eligible[:amt]
        for c in restored:
            vigor[c.name] = min(vigor_max, vigor[c.name] + 1)
        return (f"mystery cache: restored vigor to {len(restored)} character(s)"
               if restored else "mystery cache: vigor restore (no eligible characters)")
    if outcome.kind == "blessing_point":
        state.blessing_level += amt
        return f"mystery cache: +{amt} Blessing Level"
    if outcome.kind == "offer_boost":
        state.bonus_offers += amt
        return f"mystery cache: next event offers +{amt} option(s)"
    if outcome.kind == "reroll":
        state.rerolls += amt
        return f"mystery cache: +{amt} reroll(s)"
    if outcome.kind == "free_recruit":
        if not unrecruited:
            return "mystery cache: free recruit (no one left to recruit)"
        pick = rng.choice(unrecruited)
        unrecruited.remove(pick)
        active.append(pick)
        vigor[pick.name] = vigor_max
        return f"mystery cache: free recruit -- {pick.name} joins with full Vigor"
    return f"mystery cache: {outcome.kind}"


def apply_purchase(slot: EventSlot, boon_choice: int | None, state: EconomyState,
                   active: list[Character], vigor: dict[str, int], vigor_max: int,
                   unrecruited: list[Character], remaining_acts: list[Act],
                   recruit_policy: RecruitPolicy, cache: ScoreCache,
                   rng: random.Random, econ: EconomyConfig) -> str | None:
    """Returns None if the pick couldn't actually be completed (e.g. a
    reaction already hit reaction_max_level between draw and pick, or -- in
    principle -- an offered recruit is no longer in the unrecruited pool) --
    the caller must not charge flowers for a no-op."""
    if slot.kind in ("recruit_broad", "recruit_elemental"):
        still_available = [c for c in slot.recruit_options if c in unrecruited]
        if not still_available:
            return None
        fieldable = [c for c in active if vigor[c.name] > 0]
        pick = recruit_policy.pick(still_available, fieldable, remaining_acts, cache)
        unrecruited.remove(pick)
        active.append(pick)
        vigor[pick.name] = vigor_max
        return f"recruited {pick.name} ({slot.kind})"

    if slot.kind == "boon":
        # every boon is a specific reaction upgrade (round 4, R8) -- resolve
        # the target level fresh at purchase time, not the draw-time
        # snapshot baked into the option (round 3, P7): a purchase should
        # never trust state it might no longer reflect, even though the
        # panel-refresh redesign (P9) already prevents the original
        # double-purchase bug structurally (only one card can be picked per
        # panel now).
        opt = slot.boon_options[boon_choice]
        current = state.reaction_levels.get(opt.reaction_pair, 0)
        if current >= econ.reaction_max_level:
            return None
        state.reaction_levels[opt.reaction_pair] = current + 1
        state.blessing_level += econ.blessing_per_boon
        return f"boon: {reaction_display_name(opt.reaction_pair)} Blessing -> Lv.{current + 1}"

    if slot.kind == "mystery_free":
        return resolve_mystery(rng, econ.mystery_outcomes, state, active, vigor, vigor_max,
                               unrecruited)

    if slot.kind == "mystery_rare":
        return resolve_mystery(rng, econ.rare_mystery_outcomes, state, active, vigor, vigor_max,
                               unrecruited)

    return f"bought {slot.kind}"


def run_shop_phase(rng: random.Random, econ: EconomyConfig, season: Season,
                   state: EconomyState, active: list[Character], vigor: dict[str, int],
                   vigor_max: int, unrecruited: list[Character], remaining_acts: list[Act],
                   economy_policy: EconomyPolicy, team_policy: TeamPolicy,
                   recruit_policy: RecruitPolicy, cache: ScoreCache) -> list[EconomyEvent]:
    """The real mechanic (round 3, P9): a panel of `event_slots_per_break`
    cards is drawn, the policy picks at most one (or rerolls the whole panel,
    or stops), and picking anything -- including the free Mystery Cache --
    redraws a fresh panel for another round. Repeats until the policy stops,
    can't afford/doesn't want anything and has no rerolls left, or
    MAX_PANEL_ROUNDS is hit (a defensive cap, not a real game rule -- see its
    docstring). Returns one EconomyEvent per round (reroll/pick/stop), in
    order, for the caller to log as a sequence of panels."""
    events: list[EconomyEvent] = []
    for _ in range(MAX_PANEL_ROUNDS):
        slots: list[EventSlot] = []
        offered: set[str] = set()
        for _ in range(econ.event_slots_per_break):
            slot = draw_event_slot(rng, econ, season, state, unrecruited, frozenset(offered))
            offered.update(c.name for c in slot.recruit_options)
            slots.append(slot)
        panel_desc = ", ".join(s.kind for s in slots)

        decision = economy_policy.plan(slots, state, active, vigor, unrecruited,
                                       remaining_acts, team_policy, recruit_policy, cache)

        if decision.action == "reroll" and state.rerolls > 0:
            state.rerolls -= 1
            events.append(EconomyEvent("reroll", None, f"rerolled panel [{panel_desc}]", 0))
            continue

        if decision.action != "pick":
            events.append(EconomyEvent("stop", None, f"declined panel [{panel_desc}]", 0))
            break

        slot = slots[decision.slot_index]
        cost = 0 if slot.kind == "mystery_free" else slot.cost
        if cost > state.flowers:
            events.append(EconomyEvent("stop", None,
                                       f"declined panel [{panel_desc}] (can't afford pick)", 0))
            break

        detail = apply_purchase(slot, decision.boon_choice, state, active, vigor, vigor_max,
                                unrecruited, remaining_acts, recruit_policy, cache, rng, econ)
        if detail is None:
            events.append(EconomyEvent("stop", None,
                                       f"declined panel [{panel_desc}] (pick unavailable)", 0))
            break

        state.flowers -= cost
        kind = "mystery_free" if slot.kind == "mystery_free" else (
            "mystery_rare" if slot.kind == "mystery_rare" else "buy")
        events.append(EconomyEvent(kind, slot.kind, detail, cost))
    else:
        # round 4 (R2): confirmed by the user -- chaining several Mystery
        # Caches (or other picks) in one break with no real cap is
        # legitimate play, not a sim bug, so MAX_PANEL_ROUNDS is purely a
        # defensive safety valve, never expected to trip in practice. Log it
        # if it ever does, since that would mean either a pathological RNG
        # streak or a policy that never stops -- worth knowing about, not
        # silently truncating.
        events.append(EconomyEvent("stop", None,
                                   f"hit MAX_PANEL_ROUNDS={MAX_PANEL_ROUNDS} without stopping", 0))
    return events
