#!/usr/bin/env python3
"""
audiofiles.py - Find the audio file of each track, in your Music folder if needed.

Rekordbox stores the location of every track in the XML. If a file was moved, renamed, or the XML
comes from another computer, that location no longer works. This module then looks for the file
in your Music folder instead, so previews, transition markers and vibes keep working.

  python3 audiofiles.py                       check how many tracks of Database.xml can be found
  python3 audiofiles.py path/to/Database.xml
  python3 audiofiles.py --music-folder "/Volumes/Drive/Music"      (several --music-folder allowed)

The folders looked at, in this order: the folder chosen in the app (saved in settings.json), the
project's own Music/ folder (filled by src/copy_music.py), then the Music app library
(~/Music/Music/Media.localized/Music, ~/Music/Music/Media/Music or ~/Music/iTunes/iTunes Media/Music).
The other scripts accept the same --music-folder option (Set_app.py, set_builder.py, vibes.py),
which replaces that list.

If macOS does not let Terminal read your Music folder, this is reported (instead of "not found") with
how to allow it.

How a file is found, in this order:
  1. the location written in the XML, if the file is still there
  2. the same ending of that path (Artist/Album/Song.m4a) inside your Music folder
  3. the same file name anywhere in your Music folder (if several files share the name, the one
     whose folders best match the XML path, artist and album wins; if it is still a tie, the track
     is reported as ambiguous instead of guessing)
  4. the track title as file name, only if the artist's name is in the folder path as well
A wrong match would play the wrong track, so when in doubt the track is reported, not guessed.
"""
import argparse
import errno
import json
import os
import re
import time
import unicodedata

import paths

DEFAULT_FOLDERS = [paths.MUSIC_DIR] + paths.APPLE_MUSIC_FOLDERS

PERMISSION_HELP = (
    "macOS does not let Terminal read this folder. Open System Settings > Privacy & Security > "
    "Full Disk Access, turn on Terminal (or the app you start Set_app.py from: iTerm, VS Code...), "
    "then quit Terminal completely (Cmd+Q), open it again and restart the app. "
    "Or copy your music into the project once with:  python3 src/copy_music.py")
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".aif", ".aiff", ".ogg", ".oga", ".opus",
              ".mp4", ".m4p", ".wma"}
PROTECTED_EXTS = {".m4p"}        # Apple Music files with copy protection (DRM)


def _norm(s):
    """Compare names the same way whatever the Mac stored: same accents form, no capitals."""
    return unicodedata.normalize("NFC", s or "").casefold().strip()


def _stem_key(filename):
    """File name without extension and without a leading track number ('01 Song.m4a' -> 'song')."""
    stem = _norm(os.path.splitext(filename)[0])
    stem = re.sub(r"^(\d{1,3}[-.]\s*)?\d{1,3}[\s._-]+", "", stem)
    return stem.strip()


def is_protected(path):
    return os.path.splitext(path or "")[1].lower() in PROTECTED_EXTS


def _denied(err):
    return isinstance(err, PermissionError) or getattr(err, "errno", None) in (errno.EPERM, errno.EACCES)


def folder_state(folder):
    """'ok', 'missing', 'not_a_folder' or 'denied' (macOS privacy settings block Terminal).
    os.path.isdir() says False in all these cases, which hid permission problems as 'not found'."""
    folder = os.path.abspath(os.path.expanduser(folder))
    try:
        if not os.path.isdir(folder):
            os.stat(folder)                           # raises if missing or blocked
            return "not_a_folder"
        os.listdir(folder)
        return "ok"
    except OSError as err:
        if _denied(err):
            return "denied"
    # missing: is a parent folder blocked? (then macOS hides what is inside)
    parent = os.path.dirname(folder)
    while parent and parent != os.path.dirname(parent):
        if os.path.isdir(parent):
            try:
                os.listdir(parent)
            except OSError as err:
                if _denied(err):
                    return "denied"
            return "missing"
        parent = os.path.dirname(parent)
    return "missing"


def blocked_root(folder):
    """The highest folder macOS blocks on the way to folder (~/Music rather than each folder in it)."""
    folder = os.path.abspath(os.path.expanduser(folder))
    while os.path.dirname(folder) != folder and folder_state(os.path.dirname(folder)) == "denied":
        folder = os.path.dirname(folder)
    return folder


def describe_state(folder, state):
    if state == "denied":
        return f"Cannot read {folder}. {PERMISSION_HELP}"
    if state == "not_a_folder":
        return f"{folder} is a file, not a folder."
    return f"This folder does not exist: {folder}"


# --- the Music folder chosen in the app (saved in settings.json) --------------------------------
def _read_settings():
    try:
        with open(paths.SETTINGS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def saved_folder():
    return _read_settings().get("music_folder") or ""


def save_folder(folder):
    data = _read_settings()
    if folder:
        data["music_folder"] = folder
    else:
        data.pop("music_folder", None)
    with open(paths.SETTINGS_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


class AudioLocator:
    def __init__(self, folders, optional=()):
        """folders: asked for by you, each problem is reported. optional: the usual places, only
        reported when macOS blocks them (a missing one is normal)."""
        self.folders = []
        self.problems = []                               # [{"folder", "state", "message"}]
        for f, required in [(f, True) for f in folders] + [(f, False) for f in optional]:
            f = os.path.abspath(os.path.expanduser(f))
            if f in self.folders:
                continue
            state = folder_state(f)
            if state == "ok":
                self.folders.append(f)
                continue
            if state == "denied":
                f = blocked_root(f)
            if (required or state == "denied") and not any(p["folder"] == f for p in self.problems):
                self.problems.append({"folder": f, "state": state, "message": describe_state(f, state),
                                      "required": required})
        if self.folders:          # music is readable: a blocked usual place is not worth a warning
            self.problems = [p for p in self.problems if p["required"]]
        self.by_name, self.by_stem = {}, {}
        self.count = 0
        self.walk_errors = []
        self.built = False
        self.build_seconds = 0.0
        self.cache = {}

    # --- the index of your Music folder (built once, only if something is missing) -------------
    def build(self):
        if self.built:
            return
        t0 = time.time()

        def on_error(err):
            self.walk_errors.append(str(err))

        seen = set()          # the same Artist/Album/file in two folders (a copy) is indexed once
        for folder in self.folders:
            for root, dirs, files in os.walk(folder, onerror=on_error):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in files:
                    if name.startswith("."):
                        continue
                    if os.path.splitext(name)[1].lower() not in AUDIO_EXTS:
                        continue
                    full = os.path.join(root, name)
                    rel = _norm(os.path.relpath(full, folder))
                    if rel in seen:
                        continue
                    seen.add(rel)
                    self.by_name.setdefault(_norm(name), []).append(full)
                    self.by_stem.setdefault(_stem_key(name), []).append(full)
                    self.count += 1
        self.built = True
        self.build_seconds = time.time() - t0

    def _relative(self, path):
        for folder in self.folders:
            if path.startswith(folder + os.sep):
                return path[len(folder):]
        return path

    def _score(self, cand, xml_parts, track):
        """How well a candidate file's folders match what we know about the track."""
        parts = [_norm(p) for p in cand.split(os.sep) if p]
        score = 0
        for a, b in zip(reversed(parts[:-1]), reversed(xml_parts[:-1])):
            if a != b:
                break
            score += 1
        rel = _norm(self._relative(cand))
        artist, album = _norm(track.get("artist")), _norm(track.get("album"))
        if artist and artist in rel:
            score += 2
        if album and album in rel:
            score += 1
        return score

    # --- finding one track ---------------------------------------------------------------------
    def locate(self, track):
        """(path, how). how: xml, remapped, indexed, title, ambiguous or missing.
        For missing/ambiguous tracks the path is the (unusable) one from the XML."""
        import transitions          # here, so that copy_music.py works without numpy
        xml_path = transitions.location_to_path(track.get("location", ""))
        key = (xml_path, track.get("artist", ""), track.get("album", ""), track.get("name", ""))
        if key not in self.cache:                        # the answer depends on the track, not just the path
            self.cache[key] = self._locate(track, xml_path)
        return self.cache[key]

    def _locate(self, track, xml_path):
        if xml_path and os.path.isfile(xml_path):
            return xml_path, "xml"
        if not self.folders or not xml_path:
            return xml_path, "missing"

        parts = [p for p in xml_path.split(os.sep) if p]
        for folder in self.folders:                       # same ending, inside the Music folder
            for k in range(min(len(parts), 8), 0, -1):
                cand = os.path.join(folder, *parts[-k:])
                if os.path.isfile(cand):
                    return cand, "remapped"

        self.build()
        norm_parts = [_norm(p) for p in parts]
        base = os.path.basename(xml_path)
        cands = self.by_name.get(_norm(base)) or self.by_stem.get(_stem_key(base)) or []
        by_title = False
        if not cands and track.get("name"):
            cands = self.by_stem.get(_norm(track["name"])) or []
            by_title = True
        if not cands:
            return xml_path, "missing"

        scored = sorted(((self._score(c, norm_parts, track), c) for c in cands), reverse=True)
        best = scored[0][0]
        top = [c for s, c in scored if s == best]
        if by_title:                                      # strict: the artist must be in the path
            artist = _norm(track.get("artist"))
            ok = len(top) == 1 and artist and artist in _norm(self._relative(top[0]))
            return (top[0], "title") if ok else (xml_path, "missing")
        if len(cands) == 1:
            return cands[0], "indexed"
        if len(top) == 1 and best > 0:
            return top[0], "indexed"
        return xml_path, "ambiguous"


# --- shared locator used by the other scripts ---------------------------------------------------
def _default_locator():
    chosen = saved_folder()
    return AudioLocator([chosen] if chosen else [], DEFAULT_FOLDERS)


_locator = _default_locator()


def configure(folders):
    """Use these folders instead of the default ones."""
    global _locator
    _locator = AudioLocator(folders)
    return _locator


def choose_folder(folder):
    """The Music folder picked in the app: checked, saved for next time, and used from now on.
    An empty folder goes back to the usual places."""
    global _locator
    folder = os.path.abspath(os.path.expanduser(folder.strip())) if folder and folder.strip() else ""
    if folder:
        state = folder_state(folder)
        if state != "ok":
            raise ValueError(describe_state(folder, state))
    save_folder(folder)
    _locator = _default_locator()
    return _locator


def locator():
    return _locator


def locate(track):
    return _locator.locate(track)


def audio_path(track):
    """The best path for this track's audio file (an unusable path if it cannot be found)."""
    return _locator.locate(track)[0]


def describe_folders():
    loc = _locator
    lines = []
    if loc.folders:
        lines.append("Music folder: " + ", ".join(loc.folders))
    else:
        lines.append("Music folder: none found (looked for " + ", ".join(DEFAULT_FOLDERS) +
                     "). Files are only read from the paths in the XML.")
    for p in loc.problems:
        lines.append("  ! " + p["message"])
    return "\n".join(lines)


# --- command line: check how many tracks can be found --------------------------------------------
def main():
    from rb_compat import load_library, resolve_xml
    ap = argparse.ArgumentParser(description="Check that the audio file of each track can be found.")
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--music-folder", action="append", help="folder with your music (can be repeated)")
    args = ap.parse_args()
    if args.music_folder:
        configure(args.music_folder)

    tracks = load_library(resolve_xml(args.xml))
    print(describe_folders())

    results = [(t, *locate(t)) for t in tracks]
    loc = locator()
    if loc.built:
        print(f"Indexed {loc.count} audio files in {loc.build_seconds:.1f}s")
    for err in loc.walk_errors[:3]:
        print(f"  ! could not read part of the folder: {err}")
    if loc.walk_errors:
        print("    " + PERMISSION_HELP)

    how = {}
    for t, path, h in results:
        how.setdefault(h, []).append((t, path))
    protected = [(t, p) for t, p, h in results if h not in ("missing", "ambiguous") and is_protected(p)]
    labels = [("xml", "found at the location written in the XML"),
              ("remapped", "found in your Music folder (same folders)"),
              ("indexed", "found in your Music folder (by file name)"),
              ("title", "found in your Music folder (by title and artist)"),
              ("ambiguous", "several files match, not guessed"),
              ("missing", "not found")]
    print(f"\n{len(tracks)} tracks in the XML:")
    for key, text in labels:
        print(f"  {len(how.get(key, [])):>6}  {text}")
    if protected:
        print(f"  {len(protected):>6}  of the found files are protected Apple Music files (.m4p): "
              "they cannot be played or analysed")
    for key, title in (("missing", "Not found"), ("ambiguous", "Ambiguous")):
        rows = how.get(key, [])
        if rows:
            print(f"\n{title} (first 15 of {len(rows)}):")
            for t, path in rows[:15]:
                print(f"  {t['artist']} - {t['name']}   [{path}]")
    if how.get("missing") or how.get("ambiguous"):
        print("\nIf these files are in another folder, add it with --music-folder \"/path/to/folder\".")


if __name__ == "__main__":
    main()
