"""Edit-time tooling: the offline character/strength pipeline.

Nothing in here is imported by the simulator. The split is deliberate and is
the whole point of CLAUDE.md Invariant 7 surviving this feature:

    data/characters.json   the ACCOUNT (artifacts, kit quality, unlocks)
            |  tools/import_good.py   <- Genshin Optimizer GOOD export
            |  tools/build_roster.py  (runs at EDIT time, never per simulated run)
            v
    data/roster.json       the SEASON-ELIGIBLE SUBSET, in the schema engine.py
                           already understands
            |
            v
    engine.py / policies.py / simulate.py

engine.py must never import this package and must never read characters.json.
Artifacts are read *here*, once per edit, and compressed into the five coarse
fields Invariant 7 allows (build_rv, main_stat_weight, set_quality, crit_value,
er_ok). The fight model keeps running millions of times against those five
numbers and knows nothing about substats.
"""
