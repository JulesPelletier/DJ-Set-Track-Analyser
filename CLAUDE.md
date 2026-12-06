# DJ Set Track Analyser

Local DJ toolkit. `python3 Set_app.py` starts a server on 127.0.0.1:8765 and opens a page with three tools:
Build sets (Rekordbox `Database.xml`), Extract acapellas (audio-separator), Dig sets (yt-dlp on SoundCloud).

## Environment (the owner's machine)
- macOS, **Python 3.9**. Everything must stay 3.9-compatible:
  - start modules that use new type syntax (`list[dict]`, `X | None`) with `from __future__ import annotations`
  - no nested f-strings that reuse the same quote type (`f"{d["k"]}"` is 3.12+ only)
  - no `match` statements
- Apple Music `.m4p` files are DRM-protected and cannot be read or analysed.
- Terminal needs permission to read the Music folder (System Settings > Privacy & Security > Full Disk Access).
  Without it, macOS makes the folder look missing; `audiofiles.folder_state()` tells "denied" apart from "missing".
- Music is read from, in order: the folder chosen in the Extract acapellas page (saved in git-ignored `settings.json`),
  the project's `Music/` (filled by `python3 src/copy_music.py`), then the Music app library
  (`~/Music/Music/Media.localized/Music` on recent macOS, or `Media/Music`, or `~/Music/iTunes/iTunes Media/Music`).

## Layout and imports
- `Set_app.py` is the only script at the root. Every other module lives in `src/`.
- Imports are **flat**: `Set_app.py` puts `src/` on `sys.path`, and scripts in `src/` import each other as
  `import transitions`, `from rb_compat import ...`. Never write `import src.x`: it breaks
  `python3 src/<script>.py` and loads a second copy of the module.
- Folder locations come from `src/paths.py` only.
- The pages of the tools (HTML, CSS, JS) are Python strings in `src/ui_assets.py`; the Build sets page is in `Set_app.py`.
- Data folders: `Pairing/`, `Classification/`, `Sets/` (tracked as `sets/` in git; macOS is case-insensitive),
  `Scraping/`, plus `Music/`, `Acapellas/`, `Instrumentals/` (git-ignored). Do not delete them.
- `src/vibes.py` is deferred work, not dead code.

## Dependencies
- Required: `numpy`. Optional: `librosa` (audio analysis), `audio-separator[cpu]` + `ffmpeg` (acapellas),
  `yt-dlp` and `shazamio` (Dig sets).

## Checking a change
```
python3 -m py_compile Set_app.py src/*.py
python3 Set_app.py --no-browser          # then open http://127.0.0.1:8765/
python3 src/set_builder.py --start "some title" --tracks 6
python3 src/copy_music.py --dry-run      # what would be copied into Music/
```
