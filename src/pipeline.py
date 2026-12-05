#!/usr/bin/env python3
"""
pipeline.py - "Initialize": analyse your Rekordbox XML and store the pairing of every track.

This is what the Initialize button of the app runs. You can also run it from the terminal:

  python3 src/pipeline.py                      uses Database.xml in the project folder
  python3 src/pipeline.py path/to/Database.xml --top 30
  python3 src/pipeline.py --music-folder "/Volumes/Drive/Music"

It writes three files into the Pairing/ folder of the project:

  pairs.csv         for every track, its best matches (key + BPM + genre score), best first
  analysis.json     summary of the library: tracks, missing BPM/key, audio files found or not
  audio_files.csv   for every track, where its audio file was found (or why it was not)

The pairing here is the plain compatibility score of each track with every other one. While you
build a set in the app, the suggestions also take the set so far into account (BPM curve,
variety...), so they are not identical to this list; this list is the stored overview.
"""
import argparse
import csv
import datetime
import json
import os
import sys

import numpy as np

import audiofiles
import paths
from src.rb_compat import Scorer, label, load_library, resolve_xml

DEFAULT_TOP = 20
PAIRS_FILE = "pairs.csv"
ANALYSIS_FILE = "analysis.json"
AUDIO_FILE = "audio_files.csv"
AUDIO_STATES = ("xml", "remapped", "indexed", "title", "ambiguous", "missing")


def _atomic_write(path, write):
    """Write through a temporary file, so a stopped run never leaves a half-written result."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        write(fh)
    os.replace(tmp, path)


def analyse_library(tracks, progress=None):
    """Check the library. Returns (summary, rows) where rows describe each track's audio file."""
    rows = []
    states = {k: 0 for k in AUDIO_STATES}
    protected = 0
    total = len(tracks)
    for n, t in enumerate(tracks, 1):
        path, how = audiofiles.locate(t)
        found = how not in ("missing", "ambiguous")
        is_prot = found and audiofiles.is_protected(path)
        protected += is_prot
        states[how] = states.get(how, 0) + 1
        rows.append([t["id"], t["artist"], t["name"], how + (" (protected)" if is_prot else ""), path])
        if progress and (n % 25 == 0 or n == total):
            progress("Checking the audio files", n, total)
    summary = {
        "tracks": total,
        "without_bpm": sum(1 for t in tracks if not t["bpm"] or t["bpm"] <= 0),
        "without_key": sum(1 for t in tracks if not t["tonality"]),
        "without_genre": sum(1 for t in tracks if not t["genre"]),
        "audio": states,
        "audio_found": total - states["missing"] - states["ambiguous"],
        "audio_protected": protected,
    }
    return summary, rows


def build_pairs(tracks, scorer, top=DEFAULT_TOP, progress=None):
    """For every track, its `top` best matches: [(from_index, to_index, score), ...]."""
    out = []
    total = len(tracks)
    for i in range(total):
        row = scorer.row(i)
        k = min(top, total - 1)
        if k <= 0:
            continue
        best = np.argpartition(-row, k - 1)[:k]
        for j in best[np.argsort(-row[best], kind="stable")]:
            if row[j] <= 0:
                break
            out.append((i, int(j), float(row[j])))
        if progress and ((i + 1) % 25 == 0 or i + 1 == total):
            progress("Pairing the tracks", i + 1, total)
    return out


def initialize(xml_path, tracks=None, scorer=None, top=DEFAULT_TOP, progress=None,
               out_dir=None):
    """Run the whole analysis and write the Pairing/ files. Returns the summary."""
    out_dir = out_dir or paths.PAIRING_DIR
    if tracks is None:
        tracks = load_library(xml_path)
    if not tracks:
        raise ValueError("No tracks found. Is this a Rekordbox XML export?")
    if scorer is None:
        scorer = Scorer(tracks)

    summary, audio_rows = analyse_library(tracks, progress)
    pairs = build_pairs(tracks, scorer, top, progress)
    if progress:
        progress("Writing the files", 0, 1)

    def write_pairs(fh):
        w = csv.writer(fh)
        w.writerow(["from_id", "from", "to_id", "to", "score"])
        for i, j, s in pairs:
            w.writerow([tracks[i]["id"], label(tracks[i]), tracks[j]["id"], label(tracks[j]),
                        round(s, 3)])

    def write_audio(fh):
        w = csv.writer(fh)
        w.writerow(["id", "artist", "name", "status", "path"])
        w.writerows(audio_rows)

    st = os.stat(xml_path)
    summary.update({
        "xml": os.path.abspath(xml_path),
        "xml_mtime": int(st.st_mtime),
        "xml_size": st.st_size,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "top": top,
        "pairs": len(pairs),
        "music_folders": audiofiles.locator().folders,
        "folder": out_dir,
    })
    _atomic_write(os.path.join(out_dir, PAIRS_FILE), write_pairs)
    _atomic_write(os.path.join(out_dir, AUDIO_FILE), write_audio)
    _atomic_write(os.path.join(out_dir, ANALYSIS_FILE), lambda fh: json.dump(summary, fh, indent=2))
    if progress:
        progress("Done", 1, 1)
    return summary


def read_summary(out_dir=None):
    """The summary of the last Initialize, or None. Adds 'stale' when the XML changed since."""
    path = os.path.join(out_dir or paths.PAIRING_DIR, ANALYSIS_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            summary = json.load(fh)
        if not isinstance(summary, dict) or "tracks" not in summary:
            return None
    except (OSError, ValueError):
        return None
    try:
        st = os.stat(summary.get("xml", ""))
        summary["stale"] = (int(st.st_mtime), st.st_size) != (summary.get("xml_mtime"),
                                                              summary.get("xml_size"))
    except OSError:
        summary["stale"] = True
    return summary


def print_summary(s):
    a = s["audio"]
    print(f"\n{s['tracks']} tracks. Without BPM: {s['without_bpm']}, without key: {s['without_key']}")
    print(f"Audio files found: {s['audio_found']} "
          f"(XML path {a['xml']}, Music folder {a['remapped'] + a['indexed'] + a['title']}), "
          f"not found: {a['missing']}, ambiguous: {a['ambiguous']}, protected: {s['audio_protected']}")
    print(f"{s['pairs']} pairs written to {s['folder']}")


def main():
    ap = argparse.ArgumentParser(description="Analyse the Rekordbox XML and store the pairing.")
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--top", type=int, default=DEFAULT_TOP, help="matches kept per track")
    ap.add_argument("--music-folder", action="append", help="folder with your music (can be repeated)")
    args = ap.parse_args()
    if args.music_folder:
        audiofiles.configure(args.music_folder)
    xml = resolve_xml(args.xml)
    print(f"Reading {xml}")
    print(audiofiles.describe_folders())
    last = {"step": None}

    def progress(step, done, total):
        if step != last["step"] or done == total:
            print(f"  {step}: {done}/{total}")
            last["step"] = step

    print_summary(initialize(xml, top=args.top, progress=progress))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
