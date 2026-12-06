#!/usr/bin/env python3
"""
copy_music.py - Copy your music files into the project's Music/ folder, once.

The app reads Music/ first, so once the copy is done it no longer needs to read the Music app
library (which macOS often keeps Terminal from reading). Folders are kept as they are
(Artist/Album/Song.mp3). Files already copied are skipped, so you can run it again after adding music.

  python3 src/copy_music.py --dry-run            what would be copied, how many files and how big
  python3 src/copy_music.py                      copy the wav, mp3 and flac files of the Music app
  python3 src/copy_music.py --all                also m4a, aiff, aac, ogg, opus (.m4p never: DRM)
  python3 src/copy_music.py --from "/Volumes/Drive/DJ"          copy from another folder (repeatable)
  python3 src/copy_music.py --library-xml ~/Desktop/Library.xml
        copy every file listed in a Music app export (File > Library > Export Library...), wherever
        the files are on your disk: use this if your music is not inside the Music app folder.

Where it looks by default: ~/Music/Music/Media.localized/Music, ~/Music/Music/Media/Music and
~/Music/iTunes/iTunes Media/Music. If macOS blocks Terminal, it says so and how to allow it.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import sys
import time
from urllib.parse import unquote, urlparse

import audiofiles
import paths

DEFAULT_EXTS = {".wav", ".mp3", ".flac"}
ALL_EXTS = DEFAULT_EXTS | {".m4a", ".aif", ".aiff", ".aac", ".ogg", ".oga", ".opus"}


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def _safe(part):
    part = (part or "").replace("/", "-").replace(":", "-").strip().strip(".")
    return part or "Unknown"


def scan_folder(folder, exts, found, stats, errors):
    """Add (source, relative destination) for each wanted file of folder."""
    def on_error(err):
        errors.append(err)

    for root, dirs, files in os.walk(folder, onerror=on_error):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in exts:
                stats[ext] = stats.get(ext, 0) + 1
                continue
            src = os.path.join(root, name)
            found.append((src, os.path.relpath(src, folder)))


def scan_library_xml(xml_path, exts, found, stats, missing):
    """Files listed in a Music app (or iTunes) library export."""
    with open(os.path.expanduser(xml_path), "rb") as fh:
        lib = plistlib.load(fh)
    roots = [f for f in paths.APPLE_MUSIC_FOLDERS]
    for track in (lib.get("Tracks") or {}).values():
        loc = track.get("Location")
        if not loc or not loc.startswith("file://"):
            continue                                  # streamed from Apple Music, no file
        src = unquote(urlparse(loc).path)
        ext = os.path.splitext(src)[1].lower()
        if ext not in exts:
            stats[ext] = stats.get(ext, 0) + 1
            continue
        if not os.path.isfile(src):
            missing.append(src)
            continue
        rel = None
        for r in roots:
            if src.startswith(r + os.sep):
                rel = os.path.relpath(src, r)
                break
        if rel is None:                               # outside the Music app folder: Artist/Album/file
            artist = track.get("Album Artist") or track.get("Artist")
            rel = os.path.join(_safe(artist), _safe(track.get("Album")), os.path.basename(src))
        found.append((src, rel))


def main():
    ap = argparse.ArgumentParser(description="Copy your wav, mp3 and flac files into the project's Music folder.")
    ap.add_argument("--from", dest="sources", action="append", metavar="FOLDER",
                    help="folder to copy from (repeatable). Default: the Music app library")
    ap.add_argument("--library-xml", metavar="FILE",
                    help="Music app library export (File > Library > Export Library...)")
    ap.add_argument("--to", default=paths.MUSIC_DIR, help=f"where to copy (default: {paths.MUSIC_DIR})")
    ap.add_argument("--all", action="store_true", help="also copy m4a, aiff, aac, ogg and opus files")
    ap.add_argument("--dry-run", action="store_true", help="only say what would be copied")
    args = ap.parse_args()

    exts = ALL_EXTS if args.all else DEFAULT_EXTS
    dest_root = os.path.abspath(os.path.expanduser(args.to))
    found, stats, walk_errors, missing = [], {}, [], []

    blocked = []
    if args.library_xml:
        try:
            scan_library_xml(args.library_xml, exts, found, stats, missing)
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            sys.exit(f"Could not read the library export {args.library_xml}: {exc}")
        print(f"Library export: {args.library_xml}")
    sources = args.sources or ([] if args.library_xml else paths.APPLE_MUSIC_FOLDERS)
    used = []
    for folder in sources:
        folder = os.path.abspath(os.path.expanduser(folder))
        state = audiofiles.folder_state(folder)
        if state == "ok":
            if folder == dest_root or folder.startswith(dest_root + os.sep):
                print(f"Skipping {folder}: it is the destination folder.")
                continue
            used.append(folder)
            scan_folder(folder, exts, found, stats, walk_errors)
        elif state == "denied":
            blocked.append(audiofiles.blocked_root(folder))
        elif args.sources:
            print(f"! {audiofiles.describe_state(folder, state)}")

    for folder in used:
        print(f"Looking in: {folder}")
    if blocked:
        print("\n! macOS does not let Terminal read: " + ", ".join(sorted(set(blocked))))
        print("  Allow it: System Settings > Privacy & Security > Full Disk Access, turn on Terminal")
        print("  (or iTerm / VS Code if you run this from there), quit Terminal with Cmd+Q, reopen it,")
        print("  and run this command again.")
    if not used and not args.library_xml:
        if not blocked:
            print("No Music app folder found (looked in: " + ", ".join(paths.APPLE_MUSIC_FOLDERS) + ").")
            print("If your music is somewhere else, add  --from \"/path/to/your/music\"  or use --library-xml.")
        sys.exit(1)
    for err in walk_errors[:3]:
        print(f"! could not read part of the folder: {err}")

    # one source per destination (the first one wins), then what still needs copying
    plan, seen = [], set()
    for src, rel in found:
        key = audiofiles._norm(rel)
        if key in seen:
            continue
        seen.add(key)
        plan.append((src, os.path.join(dest_root, rel)))
    todo, already, size = [], 0, 0
    for src, dst in plan:
        try:
            n = os.path.getsize(src)
        except OSError as exc:
            walk_errors.append(exc)
            continue
        if os.path.isfile(dst) and os.path.getsize(dst) == n:
            already += 1
            continue
        todo.append((src, dst, n))
        size += n

    names = ", ".join(sorted(e.lstrip(".") for e in exts))
    print(f"\n{len(plan)} files ({names}) found, {already} already in {dest_root}.")
    print(f"To copy: {len(todo)} files, {human(size)}.")
    if missing:
        print(f"{len(missing)} files listed in the library export are not on the disk (first: {missing[0]})")
    skipped = {e: n for e, n in stats.items() if e in audiofiles.AUDIO_EXTS}
    if skipped.get(".m4p"):
        print(f"Not copied: {skipped.pop('.m4p')} .m4p files (Apple Music downloads, DRM: they cannot be used).")
    if skipped:
        print("Not copied (other formats): " + ", ".join(f"{n} {e}" for e, n in sorted(skipped.items()))
              + ("" if args.all else ".  Add --all to copy m4a, aiff, aac, ogg and opus too."))
    if args.dry_run or not todo:
        if args.dry_run:
            print("\nDry run: nothing was copied. Run it again without --dry-run to copy.")
        return

    os.makedirs(dest_root, exist_ok=True)
    free = shutil.disk_usage(dest_root).free
    if size > free - 512 * 1024 * 1024:
        sys.exit(f"Not enough free space: {human(size)} to copy, {human(free)} free on the disk.")

    t0, copied, failed, done_bytes = time.time(), 0, [], 0
    for i, (src, dst, n) in enumerate(todo, 1):
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".part"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)                      # never leave a half-copied file under its real name
            copied += 1
            done_bytes += n
        except OSError as exc:
            failed.append((src, exc))
            try:
                os.remove(dst + ".part")
            except OSError:
                pass
        if i % 50 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)}  {human(done_bytes)}  ({time.time() - t0:.0f}s)", flush=True)

    print(f"\nCopied {copied} files ({human(done_bytes)}) into {dest_root}.")
    if failed:
        print(f"{len(failed)} files could not be copied, for example:")
        for src, exc in failed[:5]:
            print(f"  {src}: {exc.strerror or exc}")
        if any(audiofiles._denied(exc) for _, exc in failed):
            print("  " + audiofiles.PERMISSION_HELP)
    print("Start the app (python3 Set_app.py) and open Extract acapellas: these files are listed there.")


if __name__ == "__main__":
    main()
