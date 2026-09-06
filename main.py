"""Run the simulator and print the report.

Usage:
  python main.py                        interactive launcher (menu)
  python main.py [n_runs] [team_policy]  run headlessly, as before
  python main.py --no-menu               run headlessly with the defaults

  team_policy: greedy | threshold

The launcher only appears when there are no arguments, --no-menu is absent, and
stdin is a terminal. Anything else runs the simulation directly, so roadmap
items 10 and 11 (leave-one-out, build sensitivity) can drive many unattended
batches without a menu ever getting in the way.
"""

from __future__ import annotations

import sys
import time


def run_simulation(n_runs: int = 100, policy_name: str = "threshold") -> None:
    # Imported here, not at module scope, so the launcher's menu appears
    # instantly: this stack costs ~120ms to import and the menu may never need it.
    from analytics import (format_boss_teams, format_paired_comparison, format_report,
                           format_traces, summarize)
    from models import SimConfig, load_roster, load_season
    from policies import (BestOddsOpponentPolicy, GreedyTeamPolicy, LookaheadEconomyPolicy,
                          RoleGapRecruitPolicy, ThresholdTeamPolicy, VigorAwareArcanaPolicy)
    from simulate import compare_arcana_policies, simulate_many

    roster = load_roster("data/roster.json")
    season = load_season("data/season.json")
    cfg = SimConfig(n_runs=n_runs)

    team_policy = {"greedy": GreedyTeamPolicy(),
                   "threshold": ThresholdTeamPolicy(0.85)}[policy_name]
    recruit_policy = RoleGapRecruitPolicy()
    opponent_policy = BestOddsOpponentPolicy()
    economy_policy = LookaheadEconomyPolicy()
    arcana_policy = VigorAwareArcanaPolicy()

    print(f"season:  {season.name}")
    print(f"roster:  {len(roster)} characters "
          f"({len(roster) - season.min_cast} above minimum)")
    print(f"policy:  team={team_policy.name}  recruit={recruit_policy.name}  "
          f"opponent={opponent_policy.name}  economy={economy_policy.name}  "
          f"arcana={arcana_policy.name}")
    print(f"model:   k={cfg.logistic_k}  stella_ratio={cfg.stella_ratio}")
    print()

    t0 = time.perf_counter()
    output = simulate_many(roster, season, cfg, team_policy, recruit_policy,
                           opponent_policy=opponent_policy, economy_policy=economy_policy,
                           arcana_policy=arcana_policy, progress_label="main batch")
    dt = time.perf_counter() - t0

    print(format_report(summarize(output.results, season), season))
    print(f"\nsim time: {dt:.1f}s  ({n_runs / dt:.1f} runs/sec)")
    print("\nsample traces:")
    print(format_traces(output.results))
    print("\nbest run:")
    print(format_traces([output.best_run]))
    print("\nrepresentative run (typical, not lucky -- see CLAUDE.md P3):")
    print(format_traces([output.representative_run]))
    print("\nmost successful teams per boss:")
    print(format_boss_teams(output.boss_stats, season))

    if season.arcana:
        # round 4 (R4): separate, smaller N than the main batch -- this runs
        # two MORE full batches (one per arm) on top of the one above, so
        # using the same n_runs would triple main.py's runtime by default.
        arcana_cfg = SimConfig(n_runs=min(n_runs, 500), base_seed=cfg.base_seed)
        t1 = time.perf_counter()
        cmp = compare_arcana_policies(roster, season, arcana_cfg, team_policy, recruit_policy,
                                      opponent_policy=opponent_policy)
        dt1 = time.perf_counter() - t1
        print(f"\narcana policy A/B ({dt1:.1f}s):")
        print(format_paired_comparison(cmp, "with_arcana", "without_arcana"))


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    no_menu = "--no-menu" in args
    args = [a for a in args if a != "--no-menu"]

    interactive = sys.stdin is not None and sys.stdin.isatty()
    if not args and not no_menu and interactive:
        from ui.launcher import run_menu
        if run_menu() == "quit":
            return

    n_runs = int(args[0]) if len(args) > 0 else 100
    policy_name = args[1] if len(args) > 1 else "threshold"
    run_simulation(n_runs, policy_name)


if __name__ == "__main__":
    main()
