"""The character editor: JSON API over ui/character_schema.py, served locally.

Wiring only, exactly like ui/season_editor.py. Every rule -- the tag catalogue,
validation, the derivation, the import merge, the save-then-regenerate order --
lives in character_schema.py so it can be tested without a browser, and every
number it reports comes from tools/ and engine.py rather than from a second copy
of the math.

The document itself lives in the browser and is posted back on each request, the
same shape the season editor uses. The one piece of server-side state is the
last parsed GO export: it is re-read from the editor's own copy when the user
applies an import, so what gets written is never a value that made a round trip
through the page.
"""

from __future__ import annotations

from pathlib import Path

from models import load_season
from ui import character_schema as sch
from ui.webserver import STOP, EditorServer

STATIC = Path(__file__).resolve().parent / "static"


class CharacterEditor:
    def __init__(self, characters_path=sch.CHARACTERS_PATH,
                 roster_path=sch.ROSTER_PATH, season_path=sch.SEASON_PATH):
        self.characters_path = Path(characters_path)
        self.roster_path = Path(roster_path)
        self.season_path = Path(season_path)
        self.saved = False
        self._export = None
        self.season = None
        self.season_error = None
        try:
            self.season = load_season(self.season_path)
        except Exception as exc:                          # noqa: BLE001
            # A broken or missing season must not stop the user editing their
            # account. Only the season-scoped half of the UI (eligibility, the
            # opening cast, element coverage) needs it; investment and artifacts
            # do not.
            self.season_error = f"{type(exc).__name__}: {exc}"

    # -- routes ---------------------------------------------------------
    def routes(self) -> dict:
        return {
            "/api/load": self.api_load,
            "/api/overview": self.api_overview,
            "/api/derive": self.api_derive,
            "/api/validate": self.api_validate,
            "/api/import/plan": self.api_import_plan,
            "/api/import/apply": self.api_import_apply,
            "/api/save": self.api_save,
            "/api/quit": self.api_quit,
        }

    def api_load(self, _payload: dict) -> dict:
        doc, notes = sch.load_editable(self.characters_path)
        return {
            "doc": doc,
            "notes": notes,
            "path": str(self.characters_path),
            "roster_path": str(self.roster_path),
            "vocab": sch.vocab(sch.known_sets(doc)),
            "season": self._season_summary(),
        }

    def api_overview(self, payload: dict) -> dict:
        doc = payload.get("doc") or {}
        return {"rows": sch.overview(doc, self._season())}

    def api_derive(self, payload: dict) -> dict:
        """The whole reason strength is computed at edit time: cheap enough to
        run on every keystroke, so the user sees build_rv move while typing the
        substat that moved it."""
        return sch.derive_character(payload.get("character") or {}, self._season())

    def api_validate(self, payload: dict) -> dict:
        return sch.validate(payload.get("doc") or {}, self.season)

    def api_import_plan(self, payload: dict) -> dict:
        self._export = sch.read_export(payload.get("text", ""))
        plan = sch.plan_import(payload.get("doc") or {}, self._export)
        plan["source"] = {"format": self._export.get("format"),
                          "version": self._export.get("version"),
                          "characters": len(self._export.get("characters", [])),
                          "artifacts": len(self._export.get("artifacts", [])),
                          "weapons": len(self._export.get("weapons", []))}
        return plan

    def api_import_apply(self, payload: dict) -> dict:
        if self._export is None:
            raise ValueError("no export loaded -- paste one and review the diff first")
        doc, log = sch.apply_import(payload.get("doc") or {},
                                    self._export, payload.get("accept") or {})
        return {"doc": doc, "log": log}

    def api_save(self, payload: dict) -> dict:
        doc = payload.get("doc") or {}
        result = sch.validate(doc, self.season)
        if result["errors"]:
            return {"ok": False, **result}
        if self.season is None:
            raise ValueError(f"cannot regenerate {self.roster_path} without a readable "
                             f"season file: {self.season_error}")
        written = sch.save(doc, self.characters_path, self.roster_path, self.season_path)
        self.saved = True
        return {"ok": True, **result, **written}

    def api_quit(self, _payload: dict) -> dict:
        return {"ok": True, STOP: True}

    # -- helpers --------------------------------------------------------
    def _season(self):
        if self.season is None:
            raise ValueError(f"data/season.json could not be read ({self.season_error}), "
                             f"so season-scoped answers -- eligibility, the opening "
                             f"cast, is_special_guest -- are unavailable.")
        return self.season

    def _season_summary(self) -> dict:
        if self.season is None:
            return {"error": self.season_error, "path": str(self.season_path)}
        s = self.season
        return {"path": str(self.season_path), "name": s.name,
                "elements": list(s.elements),
                "opening_characters": list(s.opening_characters),
                "special_guests": list(s.special_guests),
                "min_cast": s.min_cast, "max_cast": s.max_cast}


def edit_characters(characters_path=sch.CHARACTERS_PATH, roster_path=sch.ROSTER_PATH,
                    season_path=sch.SEASON_PATH, open_browser: bool = True) -> bool:
    """Open the character editor and block until it is closed. Returns whether
    anything was saved."""
    editor = CharacterEditor(characters_path, roster_path, season_path)
    print(f"\n  character editor -- editing {editor.characters_path}")
    print(f"  saving also regenerates {editor.roster_path} (the calculator writes it; "
          f"nothing else may)")
    if editor.season_error:
        print(f"  WARNING: could not load {editor.season_path} ({editor.season_error}); "
              f"season-scoped checks and saving are unavailable.")
    EditorServer(STATIC, editor.routes(), index="character_editor.html").serve(open_browser)
    print("  character editor closed" + ("" if editor.saved else " (nothing saved)"))
    return editor.saved
