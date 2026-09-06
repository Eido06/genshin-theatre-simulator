"""Back up, then write atomically. Shared by both editors.

Factored out of ui/season_schema.py when the character editor needed the same
two guarantees against three more files (characters.json, roster.json, and the
backups of both). Two rules live here, and both were learned the hard way:

  - **The backup is a BYTE copy, and must be verified as bytes.** The season
    editor's first version used read_text/write_text; Windows text mode turned
    every "\\n" into "\\r\\n", so a backup came back one byte per line larger
    than the file it was backing up -- and the round-trip anchor passed anyway,
    because read_text() translated the CRLF straight back on the way in.

  - **The write is a temp file in the same directory followed by os.replace.**
    Every file these editors touch is hand-maintained and irreplaceable
    (characters.json) or regenerated from one that is (roster.json). An
    interrupted save must leave the old file intact, never a truncated one.

Text is written in default text mode, deliberately: every data file in this
repo is CRLF because that is what Path.write_text produced on the Windows
machine they were written on, and a save that silently rewrote 35 characters'
worth of line endings would make every future git diff useless.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path

# A folder NAME, not a path: backups go beside the file being saved (so
# data/backups/ in the normal flow), derived from the path rather than a fixed
# constant, so a sandbox or alternate-location save does not drop its backups
# into the repo.
BACKUP_DIRNAME = "backups"


def backup_file(path: str | Path, backup_dir: str | Path | None = None) -> str | None:
    """Timestamped byte copy of `path`, or None if it does not exist yet."""
    path = Path(path)
    if not path.exists():
        return None
    backup_dir = Path(backup_dir) if backup_dir else path.parent / BACKUP_DIRNAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{path.stem}-{stamp}{path.suffix}"
    n = 1
    while dest.exists():                   # two saves inside the same second
        dest = backup_dir / f"{path.stem}-{stamp}-{n}{path.suffix}"
        n += 1
    dest.write_bytes(path.read_bytes())
    return str(dest)


def atomic_write(path: str | Path, text: str) -> int:
    """Write `text` to `path` via a temp file in the same directory, then
    os.replace. Returns the number of bytes as written on disk."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path.stat().st_size
