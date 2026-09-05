"""Aggregation over simulated runs: headline rates, failure histogram,
winning-team frequency per boss act, and a formatted report."""

from __future__ import annotations

import statistics
from collections import Counter

from engine import reaction_display_name
from models import Season
from simulate import ActTrace, RunResult


def _safe_correlation(xs: list[float], ys: list[float]) -> float | None:
    """Pearson correlation, or None if there isn't enough variance/data to
    define one (statistics.correlation raises on a constant series)."""
    if len(xs) < 2 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    return statistics.correlation(xs, ys)


def summarize(results: list[RunResult], season: Season) -> dict:
    n = len(results)
    cleared = sum(r.cleared for r in results)
    acts = [r.acts_cleared for r in results]
    stellas = [r.stellas for r in results]
    fail_hist = Counter(r.failed_at for r in results if r.failed_at is not None)

    clean = sum(r.cleared_clean for r in results)
    n_arcana = len(season.arcana)

    # round 3, P5 (round 4, R4): correlate the final act's outcome against
    # blessing level and the best achievable team's win probability at the
    # point it was faced, across every run that reached it (not just the
    # handful of keep_trace runs) -- settles whether boon purchasing or
    # roster/vigor preservation is the bigger lever. Originally used raw
    # fieldable *count* instead of best_p; that didn't discriminate (a run
    # can scrape through on 6 fieldable or fail on 9 -- WHO is left is what
    # matters, not how many), so R4 replaced it with best_p, which is a
    # direct proxy for exactly that.
    final_act_pop = [r for r in results if r.final_act_won is not None]
    final_act_outcomes = [1.0 if r.final_act_won else 0.0 for r in final_act_pop]
    final_act_blessing_corr = _safe_correlation(
        final_act_outcomes, [float(r.final_act_blessing_level) for r in final_act_pop])
    final_act_best_p_corr = _safe_correlation(
        final_act_outcomes, [r.final_act_best_p for r in final_act_pop])

    return {
        "n_runs": n,
        "clear_rate": cleared / n,
        "clean_clear_rate": clean / n,
        "avg_restarts": sum(r.restarts_used for r in results) / n,
        "avg_acts_cleared": sum(acts) / n,
        "avg_stellas": sum(stellas) / n,
        "avg_arcanas_cleared": sum(r.arcanas_cleared for r in results) / n,
        "both_arcanas_rate": (sum(r.arcanas_cleared >= n_arcana for r in results) / n
                              if n_arcana else None),
        "failure_histogram": dict(sorted(fail_hist.items())),
        "final_act_n": len(final_act_pop),
        "final_act_blessing_corr": final_act_blessing_corr,
        "final_act_best_p_corr": final_act_best_p_corr,
    }


def format_boss_teams(boss_stats: dict[int, Counter], season: Season,
                      top: int = 5) -> str:
    """Format the most successful teams per boss act, from every run's wins
    (not just traced ones -- see simulate.simulate_many's boss_stats)."""
    if not boss_stats:
        return "(no boss clears recorded)"
    act_names = {a.index: a.name for a in season.acts}
    lines = []
    for idx in sorted(boss_stats):
        counter = boss_stats[idx]
        total = sum(counter.values())
        lines.append(f"act {idx:>2} {act_names.get(idx, '?')} ({total} clears):")
        for team, count in counter.most_common(top):
            lines.append(f"    {count / total:5.1%}  {', '.join(team)}")
    return "\n".join(lines)


# Significance threshold for the EXACT two-sided McNemar p-value on
# discordant pairs (simulate._exact_mcnemar_p) -- this, not n_diverged/n, is
# what format_paired_comparison's warning is based on. Round 5: the old
# LOW_DIVERGENCE_WARN_FRAC version warned whenever n_diverged was a small
# fraction of n, which buried a real, unanimous 11/11 discordant split
# (exact p ~= 0.001 -- about as clean a paired signal as this project
# produces) behind a warning meant for a genuinely inconclusive 6-vs-5 split
# at the SAME n_diverged. Power lives in the discordant count and how
# lopsided it is, not in how much of the batch happened to diverge at all --
# see docs/history.md's 2026-08-10 entry. Diagnostic-only labeling threshold
# (Invariant 2's exception), not a balance number.
SIGNIFICANCE_ALPHA = 0.05


def format_paired_comparison(cmp: dict, label_a: str, label_b: str) -> str:
    """Generic formatter for a simulate._paired_clear_summary result -- see
    simulate.compare_arcana_policies / compare_opponent_policies for why a
    paired-CRN A/B (not an independent-samples one) is what backs both of
    these comparisons, and _paired_clear_summary's own docstring for why
    `n_diverged` (not `n`) is the comparison's *scope* (not its power),
    `z_score` is McNemar's normal-approximation test on discordant OUTCOME
    pairs, and `p_value` is the exact version of the same test -- what
    significance is actually judged against here. `label_a`/`label_b` must
    match the keys those functions were built with (e.g.
    "with_arcana"/"without_arcana")."""
    n = cmp["n"]
    n_diverged = cmp["n_diverged"]
    only_a = cmp[f"runs_only_{label_a}_cleared"]
    only_b = cmp[f"runs_only_{label_b}_cleared"]
    n_discordant = only_a + only_b
    z = cmp["z_score"]
    p_val = cmp["p_value"]
    z_s = f"{z:+.2f}" if z is not None else "n/a"
    p_s = f"{p_val:.4f}" if p_val is not None else "n/a"
    lines = [
        f"paired CRN A/B (n={n}, same seeds both arms):",
        f"  decisions diverged:               {n_diverged} / {n}"
        f"  (the rest are byte-identical between arms by construction -- CRN, same decision)",
        f"  clear rate, {label_a}: {cmp[f'clear_rate_{label_a}']:.1%}",
        f"  clear rate, {label_b}: {cmp[f'clear_rate_{label_b}']:.1%}",
        f"  runs where ONLY {label_a} cleared: {only_a}",
        f"  runs where ONLY {label_b} cleared: {only_b}",
        f"  runs where both arms agree:       {cmp['runs_agree']} / {n}",
    ]
    if n_diverged > 0:
        # the conditional effect -- of the runs that actually diverged in
        # DECISION, how many changed the OUTCOME -- is the useful number here.
        # mean_diff below averages the same effect across all n runs
        # (including the ones where nothing happened), which dilutes it the
        # larger the batch gets relative to n_discordant.
        lines.append(
            f"  of the {n_diverged} diverged runs, {n_discordant} ({n_discordant / n_diverged:.0%}) "
            f"changed the outcome ({only_a} only-{label_a}, {only_b} only-{label_b})")
    lines.append(
        f"  mean diff ({label_a} - {label_b}), batch-diluted across all n: {cmp['mean_diff']:+.3f}   "
        f"z={z_s}  p={p_s}  (exact McNemar, discordant pairs only)")
    if n_discordant == 0:
        lines.append(
            "  ** zero discordant pairs -- no information either way, not a confirmed null. **")
    elif p_val is not None and p_val >= SIGNIFICANCE_ALPHA:
        lines.append(
            f"  ** not statistically significant (exact p={p_val:.3f} on {n_discordant} discordant "
            f"pairs) -- treat as inconclusive, not a confirmed null, until more discordant pairs "
            f"accumulate. **")
    return "\n".join(lines)


def format_report(summary: dict, season: Season) -> str:
    lines = [
        f"runs:              {summary['n_runs']}",
        f"clear rate:        {summary['clear_rate']:.1%}   (clean, no restarts: {summary['clean_clear_rate']:.1%})",
        f"avg restarts used: {summary['avg_restarts']:.2f}",
        f"avg acts cleared:  {summary['avg_acts_cleared']:.2f} / {len(season.acts)}",
        f"avg stellas:       {summary['avg_stellas']:.2f}",
    ]
    if season.arcana:
        lines.append(f"avg arcanas cleared: {summary['avg_arcanas_cleared']:.2f} / {len(season.arcana)}"
                     f"   (both cleared: {summary['both_arcanas_rate']:.1%})")
        lines.append("  (clear rate by arcana-attempted vs skipped removed, round 4 R4 -- "
                     "confounded within one batch; see compare_arcana_policies for a paired A/B)")
    last_act = season.acts[-1] if season.acts else None
    if last_act is not None and summary["final_act_n"]:
        bc = summary["final_act_blessing_corr"]
        pc = summary["final_act_best_p_corr"]
        bc_s = f"{bc:+.2f}" if bc is not None else "n/a (no variance)"
        pc_s = f"{pc:+.2f}" if pc is not None else "n/a (no variance)"
        lines.append(f"act {last_act.index} ({last_act.name}) outcome correlation "
                     f"(n={summary['final_act_n']} reached): "
                     f"vs blessing_level r={bc_s}   vs best_team_p r={pc_s}")
    lines.append("failures by act:")
    total_fails = sum(summary["failure_histogram"].values()) or 1
    act_names = {a.index: a.name for a in season.acts}
    for idx, count in summary["failure_histogram"].items():
        name = act_names.get(idx, "?")
        bar = "#" * round(40 * count / total_fails)
        lines.append(f"  act {idx:>2} {name:<28} {count:>6}  {bar}")
    return "\n".join(lines)


def _format_economy_block(t: ActTrace) -> str:
    # events first, state line last: the flowers/blessing/reaction numbers
    # below are the result of these purchases, not the state they were made
    # from -- listing them first read as "starting state", which made an
    # act's own boon purchase look like it already owned the level it had
    # just bought.
    reactions = " | ".join(f"{reaction_display_name(pair)} L{level}"
                           for pair, level in t.reaction_levels_after.items())
    marks = {"buy": "+", "reroll": "~", "mystery_free": "?", "mystery_rare": "!", "stop": "."}
    lines = []
    for e in t.economy_events:
        cost_s = f" (-{e.cost}F)" if e.cost else ""
        lines.append(f"      [{marks.get(e.kind, '?')}] {e.detail}{cost_s}")
    lines.append(f"      economy (after this phase): flowers={t.flowers_after:<4} "
                 f"blessing_lvl={t.blessing_level_after:<3}  reactions[{reactions}]")
    return "\n".join(lines)


def _format_selection_block(t: ActTrace) -> str:
    """Compact 'chosen vs availability' summary -- see CLAUDE.md's Phase 1
    diagnostics. Answers: how much real choice did the policy have, and how
    much better (if at all) was the runner-up team it passed over?"""
    constraint = {"forced": "FORCED", "limited": "LIMITED"}.get(t.selection_state, "chosen")
    pool_bits = f"fieldable={t.fieldable_count}"
    if t.candidate_team_count:
        pool_bits += f" candidate_teams={t.candidate_team_count}"
    lines = [f"      selection: {constraint}  ({pool_bits})"]
    if t.exhausted:
        lines.append(f"      exhausted: {', '.join(t.exhausted)}")
    if t.runner_up_team:
        gap = t.p_win - t.runner_up_p
        lines.append(f"      runner-up: p={t.runner_up_p:.3f} (selected p={t.p_win:.3f}, "
                     f"gap={gap:+.3f})  {', '.join(t.runner_up_team)}")
    return "\n".join(lines)


def _format_explain_block(label: str, explain: list[str]) -> str:
    lines = [f"      {label}:"]
    lines.extend(f"        {line}" for line in explain)
    return "\n".join(lines)


def format_traces(results: list[RunResult], show_economy: bool = True,
                  show_selection: bool = True, show_score_explain: bool = False) -> str:
    """`show_selection`: the compact fieldable/forced/runner-up summary
    (Phase 1's acceptance bar -- merit vs. availability at a glance).
    `show_score_explain`: the full step-by-step score decomposition for the
    selected team and its runner-up (verbose -- off by default, opt in when
    the compact summary alone doesn't settle it)."""
    lines = []
    for r in results:
        if not r.trace:
            continue
        outcome = "CLEAR" if r.cleared else f"FAILED at act {r.failed_at}"
        lines.append(f"--- run {r.run_index} ({outcome}, {r.stellas} stella, "
                     f"{r.arcanas_cleared} arcana) ---")
        for t in r.trace:
            mark = "W" if t.won else "L"
            star = "*" if t.stella else " "
            act_label = f"ARC {t.act_index:>2}" if t.is_arcana else f"act {t.act_index:>2}"
            # Invariant 3: a survival fight caps offense's contribution via
            # off_credit -- printing the raw (often much higher) off_ratio
            # alone reliably reads as a scoring bug (high offense, low p) on
            # every survival fight. off=X->cap(Y) shows both: the raw ratio,
            # and the capped credit actually used in the win-probability math.
            off_s = (f"off={t.offense_ratio:.2f}->cap({t.off_credit:.2f})"
                    if t.off_credit is not None else f"off={t.offense_ratio:.2f}")
            lines.append(
                f"  [{mark}]{star} {act_label} {t.act_name:<24} "
                f"vs {t.opponent_name:<28} "
                f"p={t.p_win:.2f} {off_s} sus={t.survival_ratio:.2f}  "
                f"{', '.join(t.team)}"
            )
            if show_selection and not t.is_arcana:
                lines.append(_format_selection_block(t))
            if show_score_explain and not t.is_arcana:
                if t.score_explain:
                    lines.append(_format_explain_block("selected team", t.score_explain))
                if t.runner_up_explain:
                    lines.append(_format_explain_block("runner-up team", t.runner_up_explain))
            if show_economy and t.won and not t.is_arcana:
                lines.append(_format_economy_block(t))
    return "\n".join(lines)