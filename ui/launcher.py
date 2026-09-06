"""The interactive launcher shown by `python main.py` with no arguments.

Deliberately thin, and deliberately not on the fast path: option 1 is the
default, so running the simulation costs one Enter. Nothing here imports the
simulator or the editor at module level -- both are pulled in inside the branch
that needs them, so the menu appears instantly and a headless run never pays for
the UI stack at all.
"""

from __future__ import annotations

BANNER = r"""
  ___ _____
 |_ _|_   _|   Imaginarium Theatre -- Lunar Mode simulator
  | |  | |     Monte Carlo clear-rate estimator + diagnostics
 |___| |_|
"""

MENU = """  1) Edit season             data/season.json
  2) Edit characters         data/characters.json  (regenerates data/roster.json)
  3) Run simulation          [default -- just press Enter]
  q) Quit
"""

# Numbering follows the task spec exactly (season / characters / run), so that
# someone who read it and types "1" gets the season editor rather than kicking
# off a 1000-run batch. Running the simulation is still one keystroke: it is the
# default, so a bare Enter reaches it.
_SEASON = ("1", "s", "season")
_CHARACTERS = ("2", "c", "characters", "char")
_RUN = ("", "3", "r", "run")
_QUIT = ("q", "quit", "exit")


def run_menu() -> str:
    """Loop until the user picks Run or Quit. Editors are opened in place and
    control comes back here when they close. Returns "run" or "quit"."""
    print(BANNER)
    while True:
        print(MENU)
        try:
            choice = input("  > ").strip().lower()
        except EOFError:
            # stdin closed (piped input that ran out) -- treat as the default
            # rather than looping forever on an empty read.
            print()
            return "run"
        except KeyboardInterrupt:
            print()
            return "quit"

        if choice in _SEASON:
            from ui.season_editor import edit_season
            saved = edit_season()
            if saved:
                print("  season.json was updated. If the roster's eligibility changed, "
                      "re-run: python -m tools.build_roster")
            print()
            continue
        if choice in _CHARACTERS:
            from ui.character_editor import edit_characters
            saved = edit_characters()
            if saved:
                print("  characters.json was updated and data/roster.json was "
                      "regenerated from it by the calculator.")
            print()
            continue
        if choice in _RUN:
            return "run"
        if choice in _QUIT:
            return "quit"
        print(f"  ? '{choice}' isn't one of the options.\n")
