"""The season editor: JSON API over ui/season_schema.py, served locally.

This module is only the wiring. Every rule -- the tag catalogue, validation,
serialisation, the derived difficulty, the roster preview -- lives in
season_schema.py so it can be tested without a browser, and the numbers it
reports come from engine.py rather than from a second copy of the math.
"""

from __future__ import annotations

from pathlib import Path

from models import ELEMENTS, SimConfig, load_roster, load_season, season_from_dict
from ui import paste, season_schema as sch
from ui.webserver import STOP, EditorServer

STATIC = Path(__file__).resolve().parent / "static"


class SeasonEditor:
    def __init__(self, season_path=sch.SEASON_PATH, roster_path=sch.ROSTER_PATH):
        self.season_path = Path(season_path)
        self.roster_path = Path(roster_path)
        self.cfg = SimConfig()
        self.saved = False
        self.roster = []
        self.roster_error = None
        try:
            self.roster = load_roster(self.roster_path)
        except Exception as exc:                          # noqa: BLE001
            # A missing or half-rebuilt roster must not stop the user editing the
            # season -- the preview is the only feature that needs it, and the
            # season is often edited precisely because the roster is about to be
            # rebuilt against it.
            self.roster_error = f"{type(exc).__name__}: {exc}"

    # -- routes ---------------------------------------------------------
    def routes(self) -> dict:
        return {
            "/api/load": self.api_load,
            "/api/analyze": self.api_analyze,
            "/api/validate": self.api_validate,
            "/api/paste": self.api_paste,
            "/api/save": self.api_save,
            "/api/quit": self.api_quit,
        }

    def api_load(self, _payload: dict) -> dict:
        doc, notes = sch.load_editable(self.season_path)
        return {
            "season": doc,
            "notes": notes,
            "path": str(self.season_path),
            "roster": {
                "count": len(self.roster),
                "error": self.roster_error,
                "path": str(self.roster_path),
                "names": sorted(c.name for c in self.roster),
                "by_name": {c.name: {"element": c.element, "role": c.role,
                                     "rarity": c.rarity, "tags": list(c.tags)}
                            for c in self.roster},
            },
            "vocab": {
                "elements": sorted(ELEMENTS),
                "objectives": list(sch.OBJECTIVES),
                "tags": sch.OPPONENT_TAGS,
                "n_acts": sch.N_ACTS,
                "n_opening": sch.N_OPENING,
            },
        }

    def api_analyze(self, payload: dict) -> dict:
        """Derived difficulty + best-team preview for one opponent, live as the
        user types. Both halves go straight to engine code."""
        opp = payload.get("opponent") or {}
        out = dict(sch.derive_requirements(opp, self.cfg))
        if not self.roster:
            out["preview"] = {"error": self.roster_error or "roster is empty"}
            return out
        season = self._season_for_preview(payload.get("season"))
        out["preview"] = sch.preview_against_roster(opp, self.roster, season, self.cfg)
        return out

    def api_validate(self, payload: dict) -> dict:
        doc = payload.get("season") or {}
        result = sch.validate(doc, self.roster or None)
        result["reactions"] = sch.reaction_rows(list(doc.get("elements") or []),
                                                self.roster or None)
        return result

    def api_paste(self, payload: dict) -> dict:
        return paste.parse_block(payload.get("text", ""), payload.get("mode", "one"))

    def api_save(self, payload: dict) -> dict:
        doc = payload.get("season") or {}
        result = sch.validate(doc, self.roster or None)
        if result["errors"]:
            return {"ok": False, **result}
        written = sch.save(doc, self.season_path)
        self.saved = True
        return {"ok": True, **result, **written}

    def api_quit(self, _payload: dict) -> dict:
        return {"ok": True, STOP: True}

    # -- helpers --------------------------------------------------------
    def _season_for_preview(self, doc):
        """The preview needs a Season only for min_cast (which sets the starting
        Blessing Level) and to construct a ScoreCache. Prefer the in-editor
        document, so an unsaved min_cast change is reflected immediately; fall
        back to the file if the document is mid-edit and does not parse."""
        if doc:
            try:
                return season_from_dict(doc)
            except Exception:                             # noqa: BLE001
                pass
        return load_season(self.season_path)


def edit_season(season_path=sch.SEASON_PATH, roster_path=sch.ROSTER_PATH,
                open_browser: bool = True) -> bool:
    """Open the season editor and block until it is closed. Returns whether
    anything was saved."""
    editor = SeasonEditor(season_path, roster_path)
    print(f"\n  season editor -- editing {editor.season_path}")
    if editor.roster_error:
        print(f"  WARNING: could not load {editor.roster_path} ({editor.roster_error}); "
              f"the roster preview will be unavailable.")
    EditorServer(STATIC, editor.routes(), index="season_editor.html").serve(open_browser)
    print("  season editor closed" + ("" if editor.saved else " (nothing saved)"))
    return editor.saved
