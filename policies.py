"""Pluggable policies.

Five decision points, five policy interfaces:
  OpponentPolicy.choose(options, act, available, team_policy, cache) -> Opponent
  TeamPolicy.select(available, opponent, cache)      -> tuple of 4 Characters
  RecruitPolicy.pick(offers, roster_state, ...)      -> Character to recruit
  EconomyPolicy.plan(slots, state, ...)              -> PanelDecision (pick one/reroll/stop)
  ArcanaPolicy.decide(...)                           -> attempt an Arcana Challenge or not

All receive the ScoreCache so they can reason with the same fight model the
simulator resolves with. Add new strategies by subclassing; the simulator
doesn't care which one it gets.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

from engine import (ALL_HARD_GATE_TAGS, CITLALI_REACTION_TAG, HARD_GATE_TAGS,
                    LUNAR_CHARGE_ENABLER_TAG, LUNAR_CHARGE_TAG, ScoreCache,
                    char_offense, char_sustain)
from models import Act, ArcanaChallenge, BoonOption, Character, EconomyState, EventSlot, Opponent

CANDIDATE_POOL = 10   # prune combo search to the top-N individuals (C(10,4)=210)


SUSTAINER_SCARCITY = 8.0   # extra 'cost' of spending a healer/shielder on a non-survival opponent

# Round 4, R1: fielding a character on an easy, non-gated act has an
# opportunity cost beyond their raw stat total if they're one of the few
# fieldable characters who can satisfy an UPCOMING hard reaction gate
# (requires_freeze/requires_overload/wants_lunar_charged) -- spending them
# here can make that gate unsatisfiable later, which char_offense+
# char_sustain has no way to see (it measures individual power, not
# team-composition scarcity). This is the "minimal targeted version" of
# roadmap item 7 (full lookahead team/recruit policies): check whether
# removing a specific candidate from the CURRENTLY fieldable pool would
# break an upcoming gate, not a full future-value search.
GATE_SCARCITY_BOTTLENECK_COST = 6.0   # candidate is essential -- removing them breaks the gate
GATE_SCARCITY_BACKUP_COST = 1.5       # candidate helps satisfy it, but a redundant backup exists

# A support whose bonus depends on team composition (Chevreuse's element-lock,
# Citlali's reaction gate) can score low individually and get pruned out of
# the candidate pool before the real combo search ever checks whether their
# condition would actually be met -- verified against the current roster:
# Chevreuse ranks #11 and Citlali #19 by raw _quick_score, both just past
# CANDIDATE_POOL=10, so once the fieldable pool is much above 10 (most of a
# run, since the roster stays at 28+) they're excluded regardless of merit.
# Same shape as the existing aerial/survival boosts below -- a cheap,
# can't-verify-team-composition-yet nudge, not a guarantee their bonus fires.
QUICK_SCORE_SYNERGY_BOOST = 1.5


def _upcoming_hard_gate_tags(remaining_acts) -> set[str]:
    """Hard-gate tags (requires_*, wants_lunar_charged) on any opponent in a
    remaining act's pool. The concrete opponent for a future act isn't drawn
    yet, so any pool entry carrying the tag counts as "could matter" -- same
    treatment _lookahead_opponents already gives future acts elsewhere in
    this file."""
    tags: set[str] = set()
    for act in remaining_acts:
        for opp in act.opponents:
            tags.update(t for t in opp.tags if t in ALL_HARD_GATE_TAGS)
    return tags


def _lunar_charge_satisfiable(pool) -> bool:
    converters = sum(1 for c in pool if LUNAR_CHARGE_TAG in c.tags)
    enablers = sum(1 for c in pool if LUNAR_CHARGE_ENABLER_TAG in c.tags)
    return converters >= 2 or (converters >= 1 and enablers >= 1)


def _element_pair_satisfiable(pair: frozenset[str], pool) -> bool:
    return pair <= {c.element for c in pool}


def _gate_scarcity_cost(candidate: Character, gate_tags: set[str], pool) -> float:
    """How much fielding `candidate` elsewhere risks an upcoming hard gate,
    among `pool` (the currently fieldable roster this act). Highest when
    candidate is the one thing keeping a gate satisfiable at all; a smaller
    backup cost when they help but a redundant substitute exists; zero if
    they're irrelevant to the gate, or the gate is already unsatisfiable
    regardless (nothing left to protect)."""
    cost = 0.0
    without = [c for c in pool if c is not candidate]
    for tag in gate_tags:
        if tag == "wants_lunar_charged":
            relevant = LUNAR_CHARGE_TAG in candidate.tags or LUNAR_CHARGE_ENABLER_TAG in candidate.tags
            if not relevant or not _lunar_charge_satisfiable(pool):
                continue
            cost += (GATE_SCARCITY_BOTTLENECK_COST if not _lunar_charge_satisfiable(without)
                    else GATE_SCARCITY_BACKUP_COST)
        elif tag in HARD_GATE_TAGS:
            pair = HARD_GATE_TAGS[tag]
            if candidate.element not in pair or not _element_pair_satisfiable(pair, pool):
                continue
            cost += (GATE_SCARCITY_BOTTLENECK_COST if not _element_pair_satisfiable(pair, without)
                    else GATE_SCARCITY_BACKUP_COST)
    return cost


def _team_cost(team, opponent: Opponent, remaining_acts=(), pool=()) -> float:
    """What we 'pay' to field this team: raw power, plus a scarcity premium
    for sustainers spent where they aren't needed, plus (round 4, R1) an
    opportunity-cost premium for spending a gate-scarce character now when an
    upcoming act needs them. `remaining_acts`/`pool` are optional (default:
    no scarcity term) so callers that don't have season context -- e.g. the
    economy policy's hypothetical "what if I recruit/buy X" evaluations --
    are unaffected; only the run loop's actual per-act fielding decision (and
    opponent scouting, which fields hypothetical teams to compare options)
    passes them."""
    cost = sum(char_offense(c) + char_sustain(c) for c in team)
    if opponent.objective != "survival":
        cost += SUSTAINER_SCARCITY * sum(
            1 for c in team if c.role in ("healer", "shielder"))
    if remaining_acts and pool:
        gate_tags = _upcoming_hard_gate_tags(remaining_acts)
        if gate_tags:
            cost += sum(_gate_scarcity_cost(c, gate_tags, pool) for c in team)
    return cost


def _quick_score(c: Character, opponent: Opponent) -> float:
    """Cheap individual heuristic used only for pruning the combo search."""
    s = char_offense(c) + char_sustain(c)
    if opponent.objective == "survival" and c.role in ("healer", "shielder"):
        s *= 2.0
    if "aerial" in opponent.tags and "ranged" in c.tags:
        s *= 1.3
    if c.role == "support" and (c.buff_elements or CITLALI_REACTION_TAG in c.tags):
        s *= QUICK_SCORE_SYNERGY_BOOST
    return s


def _top_pool(available: list[Character], opponent: Opponent, size: int) -> list[Character]:
    """Individuals sorted by the cheap quick_score heuristic, truncated to
    `size` -- the candidate pool GreedyTeamPolicy/ThresholdTeamPolicy actually
    enumerate combinations over. Factored out of rank() so `_rank_extended`
    below can recompute just this cheap step to detect whether adding one
    character changes the search pool at all."""
    return sorted(available, key=lambda c: _quick_score(c, opponent), reverse=True)[:size]


def _rank_sort_key(pt: tuple[float, tuple[Character, ...]]) -> tuple:
    """Sort key for a ranked (p, team) list: p descending, then a canonical
    (sorted member names) tiebreak. The secondary key matters -- without it,
    two teams that land on the exact same p (common: many weak/strong combos
    saturate to the same value near the logistic curve's 0/1 ends) sort in
    whatever order they happened to be appended in, and `_pick`'s `min(near,
    key=_team_cost)` (near = teams within EPS of the best p) breaks ITS OWN
    ties the same way -- first occurrence wins. `_rank_pool` (always a fresh
    `combinations(pool, 4)` enumeration) and `_rank_extended` (reused
    teams first, then newly-evaluated candidate teams) build that
    pre-sort order differently, so without a canonical secondary key the
    exact-tie case picks a DIFFERENT (each individually valid, but
    different) team depending on which code path computed the ranking --
    not a wrong p value anywhere, just an underspecified tiebreak two
    equally-correct computation paths resolve differently. A canonical
    secondary key makes the full ordering -- and therefore every tiebreak
    downstream of it -- agree regardless of computation path, which is what
    Step 2's incremental search needs to be a true no-behavior-change
    optimization rather than "usually" reproduces the old result."""
    p, team = pt
    return (-p, tuple(sorted(c.name for c in team)))


def _rank_pool(pool: list[Character], opponent: Opponent, cache: ScoreCache
              ) -> list[tuple[float, tuple[Character, ...]]]:
    scored = [(cache.evaluate(team, opponent)[0], team) for team in combinations(pool, 4)]
    scored.sort(key=_rank_sort_key)
    return scored


def _rank_extended(pool_size: int, base_pool: tuple[Character, ...],
                   base_ranked: list[tuple[float, tuple[Character, ...]]],
                   available_without_candidate: list[Character], candidate: Character,
                   opponent: Opponent, cache: ScoreCache
                   ) -> tuple[list[tuple[float, tuple[Character, ...]]], tuple[Character, ...]]:
    """Exact incremental version of `_rank_pool`: given a search already run
    over `base_pool` (the quick_score-truncated candidates drawn from
    `available_without_candidate`), return the ranking for
    `available_without_candidate + [candidate]` without recomputing the whole
    C(pool_size, 4) search from scratch.

    Adding one character can only do one of two things to the truncated
    search pool: leave it unchanged (candidate doesn't crack the top
    `pool_size` by quick_score -- then the old ranking is already exactly
    right, since no new team can include a candidate who isn't even in the
    pool), or add the candidate and evict the single weakest pool member
    (candidate cracks the pool, which was already at capacity -- inserting
    one and truncating back to `pool_size` always drops exactly one). Either
    way this is the same truncate-then-C(n,4) definition `_rank_pool` uses,
    just reached incrementally, so it's exact, not approximate. Only the
    C(pool_size - 1, 3) teams that pair the candidate with 3 of the
    surviving pool members need a fresh `cache.evaluate` -- a team's p
    depends only on its own 4 members and the opponent/blessing state, never
    on who else was in the search pool, so every other team's score is
    reused verbatim from `base_ranked` (minus any team that used the evicted
    member, which the truncated search would no longer consider either way).
    """
    # Character is a plain (non-frozen) @dataclass, so its generated __eq__
    # compares all ~15 fields, not just identity -- structural equality
    # here would be correct (every Character instance in a single run is
    # already unique by construction) but needlessly expensive at this call
    # volume (profiled: this was the single largest tottime contributor in
    # the codebase after switching from id()-based checks). Every Character
    # compared below comes from the same active/fieldable list, so identity
    # is exactly equivalent to equality here and much cheaper -- same
    # convention _gate_scarcity_cost above already uses (`c is not
    # candidate`).
    new_pool = _top_pool(list(available_without_candidate) + [candidate], opponent, pool_size)
    new_pool_ids = {id(c) for c in new_pool}
    if id(candidate) not in new_pool_ids:
        return base_ranked, base_pool
    displaced = [c for c in base_pool if id(c) not in new_pool_ids]
    kept = [c for c in base_pool if id(c) in new_pool_ids]
    if not displaced:
        reused = base_ranked
    else:
        displaced_id = id(displaced[0])
        reused = [(p, t) for p, t in base_ranked if all(id(m) != displaced_id for m in t)]
    new_teams = [(cache.evaluate(t + (candidate,), opponent)[0], t + (candidate,))
                for t in combinations(tuple(kept), 3)]
    merged = reused + new_teams
    merged.sort(key=_rank_sort_key)
    return merged, tuple(new_pool)


class TeamPolicy:
    name = "base"

    def select(self, available: list[Character], opponent: Opponent,
               cache: ScoreCache, remaining_acts=()) -> tuple[Character, ...]:
        """`remaining_acts` (round 4, R1): optional -- the season acts after
        this one, used only to price the scarcity term in `_team_cost` (see
        its docstring). Omitted by callers with no season context, e.g. the
        economy policy's hypothetical purchase valuations."""
        raise NotImplementedError


class GreedyTeamPolicy(TeamPolicy):
    """Best win probability right now, ignoring the future.

    Tie-break: among teams within EPS of the best probability, field the
    cheapest one -- even a myopic player doesn't send four hypercarries at
    a slime wave when a p=1.00 budget team exists.
    """
    name = "greedy"
    EPS = 0.02
    POOL_SIZE = CANDIDATE_POOL

    def rank_and_pool(self, available, opponent, cache
                      ) -> tuple[list[tuple[float, tuple[Character, ...]]], tuple[Character, ...]]:
        """Same search as rank(), but also returns the quick_score-truncated
        pool the search actually ran over -- the `base_pool` an incremental
        `rank_extended` call needs to detect whether adding a candidate
        changes the pool at all (see `_rank_extended`)."""
        pool = tuple(_top_pool(available, opponent, self.POOL_SIZE))
        return _rank_pool(pool, opponent, cache), pool

    def rank(self, available, opponent, cache) -> list[tuple[float, tuple[Character, ...]]]:
        """Every candidate team this policy actually considered, best p
        first -- the same search select() runs, just not collapsed to one
        pick. Used by select() itself (so there's exactly one search
        implementation) and by diagnostics that need the runner-up, without
        forking the scoring math (cache.evaluate is the only thing scoring
        a team here, same as select())."""
        return self.rank_and_pool(available, opponent, cache)[0]

    def rank_extended(self, base_pool, base_ranked, available_without_candidate, candidate,
                      opponent, cache):
        """Incremental version of rank(): given a ranking already computed
        for `available_without_candidate` (as `(base_ranked, base_pool)`
        from rank_and_pool), return the ranking for
        `available_without_candidate + [candidate]` -- see `_rank_extended`
        for why this is exact, not an approximation. Used by
        LookaheadEconomyPolicy.recruit_value to avoid a from-scratch
        C(POOL_SIZE, 4) search per candidate recruit per lookahead
        opponent."""
        return _rank_extended(self.POOL_SIZE, base_pool, base_ranked,
                              available_without_candidate, candidate, opponent, cache)

    def _pick(self, scored, opponent, remaining_acts, available):
        best_p = scored[0][0]
        near = [(p, t) for p, t in scored if p >= best_p - self.EPS]
        return min(near, key=lambda pt: _team_cost(pt[1], opponent, remaining_acts, available))[1]

    def select(self, available, opponent, cache, remaining_acts=()):
        scored = self.rank(available, opponent, cache)
        return self._pick(scored, opponent, remaining_acts, available)


class ThresholdTeamPolicy(TeamPolicy):
    """Cheapest team that clears a confidence bar; saves the strong units.

    'Cheapest' = lowest summed individual power among teams with
    p >= bar + SAFETY_MARGIN. A pure p >= bar cut lets a team sitting right
    at the bar get selected on noise; the margin means only teams with real
    room above the bar compete on cost, so the policy doesn't field a
    marginal team just because it's slightly cheaper than a comfortable one.
    Falls back to greedy (highest p) when nothing clears the bar+margin.
    """
    name = "threshold"
    SAFETY_MARGIN = 0.03   # policy decision-heuristic tuning (Invariant 2) --
                            # not a balance number, just how much slack above
                            # the bar a team needs before cost, not p, decides
    POOL_SIZE = CANDIDATE_POOL + 2

    def __init__(self, bar: float = 0.85):
        self.bar = bar
        self.name = f"threshold({bar})"

    def rank_and_pool(self, available, opponent, cache
                      ) -> tuple[list[tuple[float, tuple[Character, ...]]], tuple[Character, ...]]:
        """Same search as rank(), but also returns the quick_score-truncated
        pool the search actually ran over -- see GreedyTeamPolicy's
        rank_and_pool for why an incremental rank_extended needs this."""
        pool = tuple(_top_pool(available, opponent, self.POOL_SIZE))
        return _rank_pool(pool, opponent, cache), pool

    def rank(self, available, opponent, cache) -> list[tuple[float, tuple[Character, ...]]]:
        """Every candidate team this policy actually considered, best p
        first -- same contract as GreedyTeamPolicy.rank(), so diagnostics
        (runner-up team, forced-vs-chosen) can reuse it without a second
        search implementation."""
        return self.rank_and_pool(available, opponent, cache)[0]

    def rank_extended(self, base_pool, base_ranked, available_without_candidate, candidate,
                      opponent, cache):
        """Incremental version of rank() -- see GreedyTeamPolicy.rank_extended
        and `_rank_extended` for why this is exact, not an approximation."""
        return _rank_extended(self.POOL_SIZE, base_pool, base_ranked,
                              available_without_candidate, candidate, opponent, cache)

    def _pick(self, scored, opponent, remaining_acts, available):
        qualifying = [(p, t) for p, t in scored if p >= self.bar + self.SAFETY_MARGIN]
        if not qualifying:
            return scored[0][1]
        return min(qualifying,
                   key=lambda pt: _team_cost(pt[1], opponent, remaining_acts, available))[1]

    def select(self, available, opponent, cache, remaining_acts=()):
        scored = self.rank(available, opponent, cache)
        return self._pick(scored, opponent, remaining_acts, available)


class OpponentPolicy:
    name = "base"

    def choose(self, options: list[Opponent], act: Act, available: list[Character],
               team_policy: TeamPolicy, cache: ScoreCache, remaining_acts=()) -> Opponent:
        """`remaining_acts` (round 4, R1): forwarded to team_policy.select()
        for the scouted teams, so scouting reflects the same scarcity-aware
        cost the actual fielding decision will use -- see TeamPolicy.select."""
        raise NotImplementedError


class BestOddsOpponentPolicy(OpponentPolicy):
    """Scout every presented option with the team policy and fight whichever
    the currently available characters beat most reliably."""
    name = "best_odds"

    def choose(self, options, act, available, team_policy, cache, remaining_acts=()):
        if len(options) == 1:
            return options[0]
        best_opp, best_p = options[0], -1.0
        for opp in options:
            team = team_policy.select(available, opp, cache, remaining_acts)
            p, *_ = cache.evaluate(team, opp)
            if p > best_p:
                best_opp, best_p = opp, p
        return best_opp


class RandomOpponentPolicy(OpponentPolicy):
    """No scouting -- fight whichever option was presented first."""
    name = "random"

    def choose(self, options, act, available, team_policy, cache, remaining_acts=()):
        return options[0]


class RecruitPolicy:
    name = "base"

    def pick(self, offers: list[Character], active: list[Character],
             remaining_acts: list[Act], cache: ScoreCache) -> Character:
        raise NotImplementedError


class GreedyRecruitPolicy(RecruitPolicy):
    """Take the individually strongest offer."""
    name = "greedy"

    def pick(self, offers, active, remaining_acts, cache):
        return max(offers, key=lambda c: char_offense(c) + char_sustain(c))


class RoleGapRecruitPolicy(RecruitPolicy):
    """Prefer filling a missing role (healer with no healer alive, etc.),
    otherwise take the strongest."""
    name = "role_gap"

    def pick(self, offers, active, remaining_acts, cache):
        alive_roles = {c.role for c in active}
        needs_sustain = not ({"healer", "shielder"} & alive_roles)
        # the concrete opponent for a future act isn't drawn yet, so check
        # whether survival is *possible* anywhere in its pool.
        survival_ahead = any(o.objective == "survival"
                             for a in remaining_acts for o in a.opponents)
        if needs_sustain or survival_ahead:
            sustainers = [c for c in offers if c.role in ("healer", "shielder")]
            if sustainers:
                return max(sustainers, key=char_sustain)
        return max(offers, key=lambda c: char_offense(c) + char_sustain(c))


# ---------------------------------------------------------------------------
# Economy: what to buy with Fantasia Flowers between acts
# ---------------------------------------------------------------------------

LOOKAHEAD_ACTS = 4              # how many remaining acts' pools to project purchase value against --
                                 # prioritizes boss acts (see _lookahead_opponents) since those are
                                 # disproportionately likely to be the season's real bottleneck, where
                                 # marginal power actually shows up through the logistic curve instead
                                 # of being lost in saturation against an act the roster already wins
                                 # comfortably
VIGOR_SAFETY_MARGIN = 1.15      # remaining vigor below (margin * acts_left * 4) triggers the cliff bonus
VIGOR_CLIFF_BONUS = 0.02        # small nudge for a recruit inside the safety margin but not yet in deficit --
                                 # kept modest now that recruit_value's own Δp term is scaled by remaining_acts
                                 # below, same as boon_value; this used to be the main lever and drowned out
                                 # every boon almost permanently in a deliberately vigor-tight economy (Invariant 5)
VIGOR_CRISIS_VALUE = 0.80       # recruiting to close an outright vigor deficit must outrank nearly everything --
                                 # running dry ends the whole remaining run, not just one fight
FINAL_ACT_PROXIMITY_ACTS = 3    # the final-act-strength term (below) only starts contributing once
                                 # this few acts remain, and ramps to full weight by n_remaining==1 --
                                 # CLAUDE.md Invariant 5: "at act 2 the projected final-act team is
                                 # nearly meaningless, at act 9 it's the whole game." Early on, the
                                 # projection is measured against the CURRENTLY fieldable roster, which
                                 # hasn't been vigor-depleted by the acts in between yet and reads
                                 # artificially strong -- damping it early (and skipping the extra
                                 # search entirely, see plan()) avoids both a noisy signal and paying
                                 # for a search whose answer would be discarded anyway.
FINAL_ACT_WEIGHT = 2.5          # weight on the final-act-specific marginal win-probability delta.
                                 # Independent of, and NOT diluted by, the general per-act-averaged
                                 # LOOKAHEAD_ACTS term above: that term divides by len(opponents), so a
                                 # candidate whose entire benefit is "saves the one fight that matters"
                                 # (as opposed to spreading a little value across every lookahead
                                 # opponent, which is what a boon typically does) reads as small under
                                 # it even when it is, in fact, the difference between clearing the
                                 # season and not. This term prices that specific case directly and
                                 # adds to (never replaces) the general term -- see CLAUDE.md Invariant 5.
MIN_BUY_VALUE = 0.005           # absolute floor below which a candidate isn't worth its opportunity cost
                                 # (flowers never carry over, so hoarding is pure waste -- but spending
                                 # on truly negligible options still burns finite resources, the
                                 # unrecruited bench especially, that matter more later). A slot that
                                 # doesn't clear this -- for low value OR because flowers ran out this
                                 # phase -- gets a reroll instead of a flat skip whenever a reroll charge
                                 # remains: a reroll costs no flowers, and an unused reroll has zero
                                 # terminal value at season end (same "no reason to hoard" logic as
                                 # flowers), so it's priced against the real counterfactual -- spending
                                 # nothing at all this slot -- rather than against a separate fixed
                                 # threshold that could (and did) leave both the reroll and the flowers
                                 # unused in the same phase.
MYSTERY_RARE_FALLBACK_VALUE = 0.03   # too coarse a payout table to price via cache.evaluate; a modest
                                     # fixed value keeps it competitive without crowding out a real
                                     # recruit/boon purchase
MYSTERY_FREE_FALLBACK_VALUE = 0.01   # same reasoning as MYSTERY_RARE_FALLBACK_VALUE, smaller --
                                     # a weaker payout table, but costs nothing, so it's still worth
                                     # taking over a genuinely worthless panel (round 3, P9: the free
                                     # cache is now a real pick among the panel, not auto-resolved)
FUTURE_BOON_CREDIT = 0.45       # partial credit for the option value of a reaction upgrade's
                                 # remaining, much bigger, superlinear levels -- not full credit,
                                 # since a later shop phase might spend the flowers elsewhere instead


def _lookahead_opponents(remaining_acts: list[Act], n: int = LOOKAHEAD_ACTS) -> list[Opponent]:
    """The concrete opponent for a future act isn't drawn yet, so this uses
    each act's first pool entry as a representative stand-in -- same
    documented caveat RoleGapRecruitPolicy already carries for its own
    'is survival ahead' lookahead.

    Prioritizes upcoming boss acts over just the literal next act: a boss is
    disproportionately likely to be the season's actual bottleneck (and,
    concretely this season, two of three have a hard reaction/matchup gate --
    see engine.py's HARD_GATE_TAGS/aerial_hydro), so that's where a boon's or
    recruit's marginal win-probability contribution actually registers
    instead of being swamped by logistic-curve saturation against an act the
    roster already wins comfortably.
    """
    ordered = sorted(remaining_acts, key=lambda a: (not a.is_boss, a.index))
    return [a.opponents[0] for a in ordered[:n] if a.opponents]


def _team_p(fieldable, opponent, team_policy, cache, blessing_level, reaction_levels) -> float:
    if len(fieldable) < 4:
        return 0.0
    team = team_policy.select(fieldable, opponent, cache)
    p, *_ = cache.evaluate(team, opponent, blessing_level, reaction_levels)
    return p


def _team_p_extended(fieldable, base_pool, base_ranked, candidate, opponent, cache,
                     blessing_level, reaction_levels, rank_extended_fn, pick_fn) -> float:
    """Same contract as _team_p(fieldable + [candidate], ...), but reaches
    the winning team via `rank_extended_fn` (GreedyTeamPolicy/
    ThresholdTeamPolicy.rank_extended) instead of a from-scratch select() --
    see `_rank_extended` for why this is exact. `fieldable` here is the pool
    WITHOUT candidate (matching `base_pool`/`base_ranked`, which were
    computed over it); the +1 in the length check mirrors _team_p's own
    `len(fieldable) < 4` guard on `fieldable + [candidate]`."""
    if len(fieldable) + 1 < 4:
        return 0.0
    ranked, _pool = rank_extended_fn(base_pool, base_ranked, fieldable, candidate, opponent, cache)
    team = pick_fn(ranked, opponent, (), fieldable + [candidate])
    p, *_ = cache.evaluate(team, opponent, blessing_level, reaction_levels)
    return p


def _final_act_opponent(remaining_acts: list[Act]) -> Opponent | None:
    """The season's literal final act's representative opponent -- distinct
    from `_lookahead_opponents`' boss-prioritized, LOOKAHEAD_ACTS-truncated
    window, which can push the actual final act out of view whenever a
    season has more boss acts than the window (this season's 4 boss acts
    happen to exactly fill LOOKAHEAD_ACTS=4, but that's a coincidence of the
    current data, not a structural guarantee -- see CLAUDE.md Invariant 5).
    Same "concrete opponent isn't drawn yet" convention as
    `_lookahead_opponents`: the pool's first entry stands in. `None` if
    there's nothing left, or the final act's pool is somehow empty."""
    if not remaining_acts:
        return None
    final_act = max(remaining_acts, key=lambda a: a.index)
    return final_act.opponents[0] if final_act.opponents else None


def projected_final_act_p(fieldable: list[Character], remaining_acts: list[Act],
                          team_policy: TeamPolicy, cache: ScoreCache,
                          blessing_level: int | None = None,
                          reaction_levels: dict[frozenset[str], int] | None = None) -> float:
    """Best achievable team's win probability at the season's literal final
    act, for a given hypothetical fieldable roster -- the same "is the
    endgame team actually viable" question `RunResult.final_act_best_p`
    answers once a run has completed (simulate.py), made callable mid-run
    against a hypothetical roster (a candidate recruit added, or the vigor
    an Arcana Challenge is about to spend subtracted). This is the shared
    metric CLAUDE.md Invariant 5 asks for: a body count can't tell you
    whether the roster left over can actually form a team; this can, since
    it runs the same team-selection search the run loop itself uses.

    `blessing_level`/`reaction_levels` default to the cache's ambient state
    (same convention as `ScoreCache.evaluate`) -- pass explicit values when
    the caller has just-purchased state that hasn't been written back to the
    cache yet (`LookaheadEconomyPolicy`, mid-panel); omit them when ambient
    state is already current (`VigorAwareArcanaPolicy`, which runs before
    the shop phase touches the cache for this act).

    No incremental-search optimization here (unlike `LookaheadEconomyPolicy`'s
    own `recruit_value`/`boon_value`) -- this is called far less often (once
    per pending Arcana Challenge per act-break, not once per shop-panel
    candidate across many panel rounds), so a plain `team_policy.select()`
    search is cheap enough."""
    opponent = _final_act_opponent(remaining_acts)
    if opponent is None:
        return 1.0   # nothing left to project against -- don't manufacture urgency
    return _team_p(fieldable, opponent, team_policy, cache, blessing_level, reaction_levels)


@dataclass
class PanelDecision:
    action: str                     # "pick" | "reroll" | "stop"
    slot_index: int | None = None   # index into the panel; set iff action == "pick"
    boon_choice: int | None = None  # index into slot.boon_options; set iff the picked slot is "boon"


class EconomyPolicy:
    name = "base"

    def plan(self, slots: list[EventSlot], state: EconomyState,
             active: list[Character], vigor: dict[str, int],
             unrecruited: list[Character], remaining_acts: list[Act],
             team_policy: TeamPolicy, recruit_policy: RecruitPolicy,
             cache: ScoreCache) -> PanelDecision:
        """The real mechanic (round 3, P9): a panel of `len(slots)` cards is
        drawn at once, and the player picks AT MOST ONE -- "pick", "reroll"
        (discard the whole panel for a fresh one, costs a reroll charge), or
        "stop" (done shopping this break). The driver (economy.run_shop_phase)
        applies the decision, then redraws a fresh panel and calls plan()
        again for the next round if the break continues -- so this must be a
        pure function of its inputs, same as before."""
        raise NotImplementedError


class LookaheadEconomyPolicy(EconomyPolicy):
    """Scores every candidate purchase by its estimated marginal win-
    probability contribution over the next LOOKAHEAD_ACTS acts, using the
    exact same cache.evaluate machinery the run loop itself resolves fights
    with -- so its reasoning is literally the sim's own fight model, not a
    bespoke heuristic, and stays legible in the trace. Recruiting also gets
    a flat bonus when the roster's total remaining vigor is running thin
    relative to what's left in the season. The panel is a pick-one -- this
    is a simple argmax over the (at most) 4 cards on offer, filtered to
    what's affordable; a card that doesn't clear a minimum bar triggers a
    reroll instead, budget permitting, otherwise the policy stops shopping.
    """
    name = "lookahead"

    def __init__(self):
        # Memoizes the "no purchase" baseline (base_teams/base_p) by the
        # state it actually depends on: the fieldable roster (by name),
        # blessing state, and which lookahead opponents are in play. Round 3
        # (P9) turned "how many times a break calls plan()" from a small
        # fixed count into a variable, often much larger one (a break can
        # now span many panel rounds), and most of those rounds leave this
        # state unchanged (a reroll, or a round whose picked slot isn't a
        # recruit) -- recomputing GreedyTeamPolicy's O(C(10,4)) search from
        # scratch every single call was the dominant cost (round 3, P6:
        # profiled at ~2.5s/run, vs. the ~70ms/run baseline documented
        # before the economy layer). Pure function of its key -- touches no
        # RNG, so reusing a hit can't affect CRN (Invariant 1). One
        # `LookaheadEconomyPolicy` instance is constructed per
        # `simulate_many` batch (never reused across a different
        # roster/season), so this is safe to keep for the instance's
        # lifetime rather than clearing it per run.
        self._base_cache: dict[tuple, tuple[list, list[float]]] = {}
        # recruit_value/boon_value are memoized the same way, keyed by
        # everything they actually read: candidate/option identity plus the
        # same base state key, `len(remaining_acts)` (their own scaling
        # term), and -- recruit_value only -- the roster's total vigor
        # (the one thing it reads beyond the base state, summarized to a
        # single int since only the sum matters, not each character's
        # individual vigor).
        self._recruit_value_cache: dict[tuple, float] = {}
        self._boon_value_cache: dict[tuple, float] = {}

    def _base_teams_and_p(self, fieldable, opponents, team_policy, cache, state):
        """Also returns `base_ranked`/`base_pool` (one entry per opponent,
        `None` if the team_policy doesn't expose the rank_and_pool/
        rank_extended/_pick trio) -- the full ranking and quick_score-
        truncated search pool behind each opponent's base_teams entry, which
        `recruit_value` below extends incrementally instead of re-running
        the whole combinatorial search per candidate (see `_rank_extended`).
        `base_teams`/`base_p` keep their exact previous meaning/values --
        this only adds the extra detail needed for the incremental path,
        it doesn't change the baseline computation itself."""
        key = (frozenset(c.name for c in fieldable), state.blessing_level,
              frozenset(state.reaction_levels.items()), tuple(id(o) for o in opponents))
        hit = self._base_cache.get(key)
        if hit is not None:
            return hit
        rank_and_pool_fn = getattr(team_policy, "rank_and_pool", None)
        pick_fn = getattr(team_policy, "_pick", None)
        if len(fieldable) >= 4 and rank_and_pool_fn is not None and pick_fn is not None:
            ranked_and_pool = [rank_and_pool_fn(fieldable, o, cache) for o in opponents]
            base_ranked = [rp[0] for rp in ranked_and_pool]
            base_pool = [rp[1] for rp in ranked_and_pool]
            base_teams = [pick_fn(r, o, (), fieldable) for r, o in zip(base_ranked, opponents)]
        else:
            base_ranked = [None] * len(opponents)
            base_pool = [None] * len(opponents)
            base_teams = ([team_policy.select(fieldable, o, cache) for o in opponents]
                         if len(fieldable) >= 4 else [])
        base_p = [cache.evaluate(t, o, state.blessing_level, state.reaction_levels)[0]
                 for t, o in zip(base_teams, opponents)]
        hit = (base_teams, base_p, base_ranked, base_pool)
        self._base_cache[key] = hit
        return hit

    def plan(self, slots, state, active, vigor, unrecruited, remaining_acts,
             team_policy, recruit_policy, cache):
        opponents = _lookahead_opponents(remaining_acts)
        fieldable = [c for c in active if vigor[c.name] > 0]

        # the "no purchase" baseline team + win probability per lookahead
        # opponent is identical for every candidate evaluated below --
        # compute it once instead of once per candidate (this sharing is
        # what keeps the shop phase's combinatorial team searches from
        # multiplying out of control), and memoized across plan() calls
        # too (see _base_teams_and_p).
        base_teams, base_p, base_ranked, base_pool = self._base_teams_and_p(
            fieldable, opponents, team_policy, cache, state)
        base_key = (frozenset(c.name for c in fieldable), state.blessing_level,
                   frozenset(state.reaction_levels.items()), tuple(id(o) for o in opponents))
        n_remaining = len(remaining_acts)
        have_vigor = sum(vigor[c.name] for c in active)
        rank_extended_fn = getattr(team_policy, "rank_extended", None)
        pick_fn = getattr(team_policy, "_pick", None)
        has_extend_fns = rank_extended_fn is not None and pick_fn is not None
        can_extend = has_extend_fns and all(bp is not None for bp in base_pool)

        # Final-act strength term (CLAUDE.md Invariant 5): undiluted by the
        # general per-act-averaged term above (which divides by
        # len(opponents), burying a candidate whose whole benefit is "saves
        # the one fight that decides the run" under near-zero deltas on the
        # other, already-comfortable lookahead opponents) and weighted by
        # proximity to the end. Skipped entirely -- no extra search, zero
        # contribution -- once proximity is 0: early-game this metric is
        # measured against a fieldable pool that hasn't been vigor-depleted
        # by the acts in between yet, so it reads artificially strong and
        # isn't worth paying for (see FINAL_ACT_PROXIMITY_ACTS).
        final_opponent = _final_act_opponent(remaining_acts)
        final_proximity = (min(1.0, FINAL_ACT_PROXIMITY_ACTS / n_remaining)
                           if final_opponent is not None and n_remaining > 0 else 0.0)
        f_team = f_p = f_ranked = f_pool = None
        if final_proximity > 0.0:
            final_idx = next((idx for idx, o in enumerate(opponents) if o is final_opponent), None)
            if final_idx is not None and final_idx < len(base_teams):
                # already part of the general lookahead window (this season,
                # LOOKAHEAD_ACTS covers every boss act, so it always is) --
                # reuse rather than paying for a second search.
                f_team, f_p = base_teams[final_idx], base_p[final_idx]
                f_ranked, f_pool = base_ranked[final_idx], base_pool[final_idx]
            else:
                # future-proofing: a season with more boss acts than
                # LOOKAHEAD_ACTS could push the final act out of the general
                # window entirely. _base_teams_and_p memoizes by the
                # opponents tuple, so this is its own cache entry, not a
                # duplicate of the general one.
                f_teams, f_ps, f_rankeds, f_pools = self._base_teams_and_p(
                    fieldable, [final_opponent], team_policy, cache, state)
                if f_teams:
                    f_team, f_p = f_teams[0], f_ps[0]
                    f_ranked, f_pool = f_rankeds[0], f_pools[0]

        def final_act_recruit_delta(candidate: Character) -> float:
            if f_team is None:
                return 0.0
            if has_extend_fns and f_ranked is not None and f_pool is not None:
                boosted = _team_p_extended(fieldable, f_pool, f_ranked, candidate, final_opponent,
                                           cache, state.blessing_level, state.reaction_levels,
                                           rank_extended_fn, pick_fn)
            else:
                boosted = _team_p(fieldable + [candidate], final_opponent, team_policy, cache,
                                  state.blessing_level, state.reaction_levels)
            return FINAL_ACT_WEIGHT * final_proximity * max(0.0, boosted - f_p)

        def final_act_boon_delta(new_level: int, new_reactions: dict[frozenset[str], int]) -> float:
            if f_team is None:
                return 0.0
            p1, *_ = cache.evaluate(f_team, final_opponent, new_level, new_reactions)
            return FINAL_ACT_WEIGHT * final_proximity * max(0.0, p1 - f_p)

        def recruit_value(candidate: Character) -> float:
            rkey = (candidate.name, base_key, n_remaining, have_vigor)
            hit = self._recruit_value_cache.get(rkey)
            if hit is not None:
                return hit
            value = _recruit_value_uncached(candidate)
            self._recruit_value_cache[rkey] = value
            return value

        def _recruit_value_uncached(candidate: Character) -> float:
            if not opponents:
                return final_act_recruit_delta(candidate)
            if can_extend:
                # Step 2 (incremental team search): reuse the ranking
                # _base_teams_and_p already computed for `fieldable` instead
                # of re-running a from-scratch C(POOL_SIZE, 4) search for
                # `fieldable + [candidate]` -- see `_rank_extended` for why
                # this is exact. This was, by a wide margin, the dominant
                # cost of the shop phase (profiled: recruit_value's
                # from-scratch re-search was ~63% of total simulate_many
                # runtime before this) -- every reaction pair/candidate
                # combination in a panel used to pay for its own full search.
                boosted = sum(_team_p_extended(fieldable, bp, br, candidate, o, cache,
                                               state.blessing_level, state.reaction_levels,
                                               rank_extended_fn, pick_fn)
                             for bp, br, o in zip(base_pool, base_ranked, opponents))
            else:
                boosted = sum(_team_p(fieldable + [candidate], o, team_policy, cache,
                                      state.blessing_level, state.reaction_levels)
                             for o in opponents)
            per_act_value = max(0.0, boosted - sum(base_p)) / len(opponents)
            # a recruited character stays active for the rest of the season
            # too, not just the lookahead sample -- same reasoning as
            # boon_value's remaining_acts scaling, so the two compete on a
            # consistent basis instead of the vigor bonus below being the
            # only thing that ever mattered.
            value = per_act_value * max(1, n_remaining)
            needed = n_remaining * 4
            if have_vigor < needed:
                # deficit: scale the urgency bonus by how much of the
                # season's remaining vigor need is currently unmet, rather
                # than firing the same flat bonus for any deficit at all.
                # Early-game the gap starts large (12 starting vs. 40
                # needed) and closes gradually over many shop phases by
                # design -- treating every one of those phases as an
                # equally dire emergency let this override dominate the
                # knapsack ranking for most of the run, crowding out boons
                # regardless of their own value (see policies.py history --
                # a flat 0.80 essentially never lost to a boon). A deficit
                # near the full needed amount (severity -> 1) still gets
                # close to the full VIGOR_CRISIS_VALUE, preserving the
                # original fix's guarantee for a genuine emergency
                # (Invariant 5's vigor-bankruptcy regression); a deficit
                # that's nearly closed already (severity -> 0) now lets a
                # good boon compete on its own merit instead of losing to
                # every recruit candidate unconditionally.
                severity = min(1.0, (needed - have_vigor) / needed)
                value += VIGOR_CRISIS_VALUE * severity
            elif have_vigor < needed * VIGOR_SAFETY_MARGIN:
                value += VIGOR_CLIFF_BONUS
            value += final_act_recruit_delta(candidate)
            return value

        def boon_value(opt: BoonOption) -> float:
            bkey = (opt.reaction_pair, opt.reaction_level_after, base_key, n_remaining)
            hit = self._boon_value_cache.get(bkey)
            if hit is not None:
                return hit
            value = _boon_value_uncached(opt)
            self._boon_value_cache[bkey] = value
            return value

        def _boon_value_uncached(opt: BoonOption) -> float:
            # every boon is a specific reaction upgrade (round 4, R8) -- no
            # generic-buff branch to consider anymore.
            if not base_teams:
                return 0.0
            new_level = state.blessing_level + 1
            new_reactions = dict(state.reaction_levels)
            new_reactions[opt.reaction_pair] = opt.reaction_level_after

            # reaction-upgrade levels are superlinear (see
            # REACTION_BLESSING_LEVEL_BONUS in engine.py) -- a myopic
            # one-step lookahead undervalues an early level, since its own
            # bonus is small even though it's a prerequisite for the much
            # bigger levels ahead. Credit part of that option value: how
            # much MORE this reaction would be worth if fully maxed from
            # here, using the same team/opponents as a stand-in for "this
            # purchase is a step toward that bigger future payoff."
            maxed_reactions = None
            if opt.reaction_level_after < cache.cfg.economy.reaction_max_level:
                maxed_reactions = dict(state.reaction_levels)
                maxed_reactions[opt.reaction_pair] = cache.cfg.economy.reaction_max_level

            immediate_total = 0.0
            future_total = 0.0
            for team, o, p0 in zip(base_teams, opponents, base_p):
                p1, *_ = cache.evaluate(team, o, new_level, new_reactions)
                immediate_total += max(0.0, p1 - p0)
                if maxed_reactions is not None:
                    p_max, *_ = cache.evaluate(team, o, new_level, maxed_reactions)
                    future_total += max(0.0, p_max - p1)

            per_act_value = immediate_total / len(opponents)
            if maxed_reactions is not None:
                per_act_value += (future_total / len(opponents)) * FUTURE_BOON_CREDIT

            # a boon's buff is permanent -- it helps every remaining act,
            # not just the single lookahead sample above. recruit_value's
            # equivalent blind spot is covered by the vigor-crisis override
            # (which reasons about the whole season already); boons have no
            # such backstop, so without this they read as near-worthless
            # next to a recruit even when they're a much bigger total swing.
            value = per_act_value * max(1, len(remaining_acts))
            value += final_act_boon_delta(new_level, new_reactions)
            return value

        candidates: list[tuple[int, float, int, int | None]] = []  # (slot_idx, value, cost, boon_choice)
        for i, slot in enumerate(slots):
            if slot.kind in ("recruit_broad", "recruit_elemental"):
                if not slot.recruit_options:
                    continue
                best = recruit_policy.pick(list(slot.recruit_options), fieldable,
                                           remaining_acts, cache)
                candidates.append((i, recruit_value(best), slot.cost, None))
            elif slot.kind == "boon":
                if not slot.boon_options:
                    continue
                value, choice = max((boon_value(opt), j) for j, opt in enumerate(slot.boon_options))
                candidates.append((i, value, slot.cost, choice))
            elif slot.kind == "mystery_rare":
                # too coarse a payout table to price via cache.evaluate; a
                # modest fixed value keeps it competitive when flowers are
                # otherwise idle without letting it crowd out a real
                # recruit/boon purchase
                candidates.append((i, MYSTERY_RARE_FALLBACK_VALUE, slot.cost, None))
            elif slot.kind == "mystery_free":
                # round 3 (P9): no longer auto-resolved -- it's just another
                # card in the panel now, free but with the same coarse,
                # can't-price-precisely payout table as the rare cache.
                candidates.append((i, MYSTERY_FREE_FALLBACK_VALUE, 0, None))

        # Flowers never carry over between runs -- anything still unspent
        # when the season ends is pure waste, so there's no reason to hoard
        # once a good-enough option is available. Pick the single best
        # affordable card in the panel (round 3, P9: only one pick per
        # panel now, so this is a plain argmax, not a knapsack); if nothing
        # clears MIN_BUY_VALUE, reroll the whole panel for a fresh draw
        # whenever a charge remains (free in flowers, zero terminal value if
        # left unused at season end -- strictly at least as good as
        # stopping here), otherwise stop shopping this break.
        affordable = [c for c in candidates if state.flowers >= c[2]]
        if affordable:
            i, value, _cost, choice = max(affordable, key=lambda c: c[1])
            if value >= MIN_BUY_VALUE:
                return PanelDecision("pick", slot_index=i, boon_choice=choice)
        if state.rerolls > 0:
            return PanelDecision("reroll")
        return PanelDecision("stop")


# ---------------------------------------------------------------------------
# Arcana: whether to spend vigor on an optional Lunar Arcana attempt
# ---------------------------------------------------------------------------

ARCANA_MIN_WIN_PROB = 0.5   # don't gamble scarce vigor on a coin-flip-or-worse attempt
ARCANA_VIGOR_SAFETY_MARGIN = 1.3    # bumped from 1.15 (round 3, P1) -- the old margin still let
                                     # traced runs attempt+clear both challenges and still arrive
                                     # at act 10 with exactly 6 fieldable (4 needed, 2 spare) and
                                     # lose. Applied ONLY to the mandatory-acts term now (see
                                     # mandatory_need below), not diluted across a shared sum with
                                     # the other-pending-challenge reserve, so it protects the acts
                                     # the run MUST clear specifically.
ARCANA_MIN_FIELDABLE_BUFFER = 4     # additionally require at least this many MORE distinct
                                     # fieldable bodies than the bare 4 a team needs, before even
                                     # considering spending some of them here -- the vigor-point
                                     # sum above can look sufficient while concentrated in too few
                                     # distinct characters to actually field a team (each act needs
                                     # 4 DISTINCT people, not 4 points however distributed). This is
                                     # the "bare parity isn't safe" gap a points-only margin can't
                                     # close by itself.
FINAL_ACT_ARCANA_MAX_DROP = 0.02    # CLAUDE.md Invariant 5: the checks above are all body-count-based
                                     # (points, distinct fieldable) -- none of them can see whether the
                                     # SPECIFIC four characters this attempt would spend vigor on are
                                     # exactly who the literal final act needs. Decline whenever
                                     # attempting would drop projected_final_act_p by more than this,
                                     # even if every body-count check above passed -- alongside those
                                     # checks, not instead of them. Small: this is meant to catch only
                                     # a real, specific threat to the final act, not to make the policy
                                     # generally more timid (the vigor-crisis dynamics documented in
                                     # docs/history.md's 2026-08-10 arcana entry are a separate, already
                                     # -measured problem this isn't meant to re-solve by itself).


class ArcanaPolicy:
    name = "base"

    def decide(self, challenge: ArcanaChallenge, active: list[Character],
              vigor: dict[str, int], remaining_acts: list[Act],
              max_restarts: int, team_policy: TeamPolicy, cache: ScoreCache,
              other_pending_arcana: int = 0,
              arcana_max_restarts: int = 0) -> tuple[Character, ...] | None:
        """Return the team to field if this Arcana Challenge should be
        attempted right now, or None to skip it (this time -- it stays
        available and may be reconsidered at a later act-break).

        `other_pending_arcana`: count of other not-yet-cleared Arcana
        Challenges (attempted-or-not) that may still want vigor later --
        without this, evaluating each challenge in isolation lets a run
        pass every individual affordability check while still overdrawing
        vigor in total once every challenge gets attempted.

        `arcana_max_restarts`: how many more times EACH pending challenge
        (this one, and any other still-pending one) may be re-attempted at a
        later act-break after its first try -- needed to size a reservation
        for other pending challenges that actually accounts for their worst-
        case remaining vigor draw, not just one attempt each.
        """
        raise NotImplementedError


class VigorAwareArcanaPolicy(ArcanaPolicy):
    """Only attempts when it provably won't dip into the vigor the
    remaining main acts (and any other pending Arcana Challenge, worst-case
    re-attempts included) still need, when there's a healthy surplus of
    distinct fieldable bodies to spend some of on optional content, and only
    when the *cumulative* win chance across the restart budget clears a bar
    -- not worth spending real vigor chasing long odds on facultative
    content."""
    name = "vigor_aware"

    def decide(self, challenge, active, vigor, remaining_acts, max_restarts,
              team_policy, cache, other_pending_arcana=0, arcana_max_restarts=0):
        fieldable = [c for c in active if vigor[c.name] > 0]
        if len(fieldable) < 4 + ARCANA_MIN_FIELDABLE_BUFFER:
            return None   # not enough distinct bodies in reserve to spend some here

        # The mandatory acts must clear their own margin on their own --
        # lumping their need together with the other-pending-challenge
        # reserve into one shared, margin-scaled sum (the old formula) lets
        # a large pending reserve crowd out slack that was supposed to be
        # protecting the acts the run MUST clear to finish at all. Other
        # pending challenges get a separate reserve instead: one attempt
        # each, not a full arcana_max_restarts-deep worst case for every one
        # of them simultaneously -- that combination (verified empirically,
        # round 3 P1 recalibration) demanded ~44 vigor just to consider a
        # first attempt with 2 challenges pending, which is essentially
        # unreachable and made the policy never attempt anything at all.
        # Reasoning about a SPECIFIC challenge's own potential re-attempts
        # doesn't belong here anyway -- that's re-evaluated fresh (with
        # then-current vigor) the next time this same challenge comes up for
        # a decision, at a later act-break.
        mandatory_need = len(remaining_acts) * 4
        other_pending_reserve = other_pending_arcana * 4
        have_vigor = sum(vigor[c.name] for c in active)
        if have_vigor - 4 - other_pending_reserve < mandatory_need * ARCANA_VIGOR_SAFETY_MARGIN:
            return None   # attempting would risk eating into what the main run still needs

        # round 4 (R1): pass remaining_acts through so fielding this optional
        # attempt is scarcity-aware too -- spending a gate-scarce character
        # here competes with the same upcoming mandatory acts as any other
        # fielding decision.
        team = team_policy.select(fieldable, challenge, cache, remaining_acts)
        p, *_ = cache.evaluate(team, challenge)
        p_cumulative = 1.0 - (1.0 - p) ** (1 + max_restarts)
        if p_cumulative < ARCANA_MIN_WIN_PROB:
            return None

        # CLAUDE.md Invariant 5: "will spending 4 vigor here hurt me later" is
        # unanswerable from a body count and answerable from projected
        # final-act strength -- the checks above can all pass (plenty of
        # points, plenty of distinct bodies) while this specific team happens
        # to be exactly who the final act needs. Ambient blessing/reaction
        # state is already current for this act (cache.set_blessing_state was
        # called at the top of the run loop's act iteration, same as the win
        # roll two lines up), so no explicit override is passed here, unlike
        # LookaheadEconomyPolicy mid-panel.
        final_p_before = projected_final_act_p(fieldable, remaining_acts, team_policy, cache)
        vigor_after = dict(vigor)
        for c in team:
            vigor_after[c.name] -= 1
        fieldable_after = [c for c in active if vigor_after[c.name] > 0]
        final_p_after = projected_final_act_p(fieldable_after, remaining_acts, team_policy, cache)
        if final_p_before - final_p_after > FINAL_ACT_ARCANA_MAX_DROP:
            return None

        return team


class NeverArcanaPolicy(ArcanaPolicy):
    """Never attempts any Arcana Challenge. Round 4 (R4): the baseline arm
    for a paired-CRN A/B against VigorAwareArcanaPolicy (see
    simulate.compare_arcana_policies) -- within a single batch, WHICH runs
    attempt arcana is itself a function of roster strength (spare vigor), so
    a same-batch attempted-vs-skipped clear-rate split is confounded (the
    attempting runs were already the stronger runs). A same-seed A/B against
    "never attempt at all" isolates the arcana decision itself."""
    name = "never"

    def decide(self, challenge, active, vigor, remaining_acts, max_restarts,
              team_policy, cache, other_pending_arcana=0, arcana_max_restarts=0):
        return None