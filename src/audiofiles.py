#!/ucd ../bin/env python3
"""
audiofiles.py - Find the audio file of each track, in your Music folder if needed.

Rekordbox stores the location of every track in the XML. If a file was moved, renamed, or the XML
comes from another computer, that location no longer works. This module then looks for the file
in your Music folder instead, so previews, transition markers and vibes keep working.

  python3 audiofiles.py                       check how many tracks of Database.xml can be found
  python3 audiofiles.py path/to/Database.xml
  python3 audiofiles.py --music-folder "/Volumes/Drive/Music"      (several --music-folder allowed)

The default folder is set in DEFAULT_FOLDERS below. The other scripts accept the same
--music-folder option (set_app.py, set_builder.py, vibes.py).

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
import os
import re
import sys
import time
import unicodedata

import transitions

DEFAULT_FOLDERS = [
    "/Users/julespelletier/Music/Music/Media.localized",
    os.path.expanduser("~/Music/Music/Media.localized"),
]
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


class AudioLocator:
    def __init__(self, folders):
        self.folders = []
        for f in folders:
            f = os.path.expanduser(f)
            if os.path.isdir(f) and f not in self.folders:
                self.folders.append(f)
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

        for folder in self.folders:
            for root, dirs, files in os.walk(folder, onerror=on_error):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in files:
                    if name.startswith("."):
                        continue
                    if os.path.splitext(name)[1].lower() not in AUDIO_EXTS:
                        continue
                    full = os.path.join(root, name)
                    self.by_name.setdefault(_norm(name), []).append(full)
                    self.by_stem.setdefault(_stem_key(name), []).append(full)
                    self.count += 1
        self.built = True
        self.build_seconds = time.time() - t0

    def _relative(self, path):
        for folder in self.folders:
            if path.startswith(folder):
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
_locator = AudioLocator(DEFAULT_FOLDERS)


def configure(folders):
    """Use these folders instead of the default ones."""
    global _locator
    _locator = AudioLocator(folders)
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
    if loc.folders:
        return "Music folder: " + ", ".join(loc.folders)
    return ("Music folder: none found (looked for " + ", ".join(DEFAULT_FOLDERS) +
            "). Files are only read from the paths in the XML.")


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
    missing_folders = [f for f in (args.music_folder or DEFAULT_FOLDERS[:1])
                       if not os.path.isdir(os.path.expanduser(f))]
    for f in missing_folders:
        print(f"  ! this folder does not exist: {f}")

    results = [(t, *locate(t)) for t in tracks]
    loc = locator()
    if loc.built:
        print(f"Indexed {loc.count} audio files in {loc.build_seconds:.1f}s")
    for err in loc.walk_errors[:3]:
        print(f"  ! could not read part of the folder: {err}")
    if loc.walk_errors:
        print("    On macOS: System Settings > Privacy & Security > Files and Folders (or Full Disk "
              "Access), and allow Terminal.")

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
