"""Editor UIs for the hand-maintained data files (season, characters).

Edit-time only. Nothing in the simulator imports this package -- the same
one-way rule tools/ follows (CLAUDE.md Invariant 7): ui/ may import engine,
models and policies, never the reverse. main.py imports it lazily, inside
the menu branch, so a headless `python main.py 2000 threshold` never pays
for it.
"""
