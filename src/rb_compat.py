#!/usr/bin/env python3
"""
rb_compat.py - Rank mixable tracks in your Rekordbox library by key + BPM (+ genre).

Export your collection first:  rekordbox > File > Export Collection in xml format

Usage:
  python3 src/rb_compat.py --track "partial title or artist" --top 15
  python3 src/rb_compat.py --export Pairing/pairs.csv --top 20
(uses Database.xml in the project folder; or give the path first: python3 src/rb_compat.py path/to/Database.xml ...)

Needs: numpy  (python3 -m pip install numpy)
"""
import argparse
import csv
import os
import re
import sys
import xml.etree.ElementTree as ET

import numpy as np

import paths

# --- Finding your Rekordbox export -----------------------------------------
DEFAULT_XML_NAMES = ["Database.xml", "Database", "database.xml"]


def resolve_xml(arg=None):
    """Find the Rekordbox export: the given path (with or without .xml), or Database.xml
    in the project folder (next to Set_app.py), the current folder or src/."""
    folders = [paths.ROOT, os.getcwd(), paths.SRC_DIR]
    candidates = []
    if arg:
        candidates += [arg, arg + ".xml"]
        if not os.path.isabs(arg):
            for f in folders:
                candidates += [os.path.join(f, arg), os.path.join(f, arg + ".xml")]
    else:
        for f in folders:
            candidates += [os.path.join(f, name) for name in DEFAULT_XML_NAMES]
    for c in candidates:
        if os.path.isfile(c):
            return c
    sys.exit("Could not find your Rekordbox export" + (f" '{arg}'" if arg else "") +
             ". Put Database.xml next to Set_app.py, or pass its full path.")


# --- Key handling -----------------------------------------------------------
MAJOR = {"C": 8, "G": 9, "D": 10, "A": 11, "E": 12, "B": 1, "F#": 2, "GB": 2,
         "C#": 3, "DB": 3, "G#": 4, "AB": 4, "D#": 5, "EB": 5, "A#": 6, "BB": 6, "F": 7}
MINOR = {"A": 8, "E": 9, "B": 10, "F#": 11, "GB": 11, "C#": 12, "DB": 12, "G#": 1,
         "AB": 1, "D#": 2, "EB": 2, "A#": 3, "BB": 3, "F": 4, "C": 5, "G": 6, "D": 7}


def to_camelot(tonality):
    """Return (number 1-12, 'A'|'B') or None. Accepts '8A' or 'Am' / 'F#m' / 'Bb'."""
    if not tonality:
        return None
    t = tonality.strip().upper().replace("♯", "#").replace("♭", "B")
    m = re.fullmatch(r"(\d{1,2})([AB])", t)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(1)), m.group(2)
    m = re.fullmatch(r"([A-G][#B]?)(M|MIN|MINOR)?", t)
    if not m:
        return None
    note, minor = m.group(1), m.group(2) is not None
    table = MINOR if minor else MAJOR
    if note not in table:
        return None
    return table[note], "A" if minor else "B"


def key_score(k1, k2):
    """Harmonic compatibility on the Camelot wheel, 0..1."""
    if k1 is None or k2 is None:
        return 0.3  # unknown key: don't exclude, but rank low
    (n1, l1), (n2, l2) = k1, k2
    d = min((n1 - n2) % 12, (n2 - n1) % 12)  # distance around the wheel
    if l1 == l2:
        if d == 0:
            return 1.0
        if d == 1:
            return 0.9
        if d == 2:
            return 0.5   # "energy boost" style move
        return 0.0
    # different letter (major <-> minor)
    if d == 0:
        return 0.85      # relative major/minor
    return 0.0


def bpm_score(b1, b2):
    """1.0 within 2%, fading to 0 at 8%. Also considers half/double time."""
    if not b1 or not b2:
        return 0.3
    best = 0.0
    for mult in (1.0, 2.0, 0.5):
        diff = abs(b1 - b2 * mult) / b1
        s = 1.0 if diff <= 0.02 else max(0.0, 1 - (diff - 0.02) / 0.06)
        # half/double time is mixable but less smooth
        best = max(best, s * (1.0 if mult == 1.0 else 0.7))
    return best


# --- Library loading --------------------------------------------------------
def load_library(path):
    root = ET.parse(path).getroot()
    tracks = []
    seen = set()
    for t in root.iter("TRACK"):
        if t.get("Name") is None:
            continue  # skips playlist references, which only carry a Key attribute
        location = t.get("Location", "")
        if location and location in seen:
            continue  # the same file imported twice in Rekordbox: keep the first entry only
        seen.add(location)
        try:
            bpm = float(t.get("AverageBpm") or 0)
        except ValueError:
            bpm = 0.0
        tempo = t.find("TEMPO")  # first beat of the Rekordbox beatgrid, in seconds
        try:
            first_beat = float(tempo.get("Inizio")) if tempo is not None else 0.0
        except (TypeError, ValueError):
            first_beat = 0.0
        tracks.append({
            "id": t.get("TrackID"),
            "location": t.get("Location", ""),
            "album": t.get("Album", ""),
            "first_beat": first_beat,
            "name": t.get("Name", ""),
            "artist": t.get("Artist", ""),
            "bpm": bpm,
            "tonality": t.get("Tonality", ""),
            "camelot": to_camelot(t.get("Tonality", "")),
            "genre": (t.get("Genre") or "").strip().lower(),
            "seconds": int(float(t.get("TotalTime") or 0)),
        })
    return tracks


class Scorer:
    """Key + BPM + genre compatibility. rows(R) scores the tracks in R against the whole
    library, so you never have to hold the full n x n table in memory."""

    def __init__(self, tracks, genre_bonus=0.1):
        self.genre_bonus = genre_bonus
        self.n = len(tracks)
        self.bpm = np.array([t["bpm"] for t in tracks], dtype=float)
        keys = [t["camelot"] for t in tracks]
        self.num = np.array([k[0] if k else 0 for k in keys])
        self.letter_b = np.array([(k[1] == "B") if k else False for k in keys])
        self.known = np.array([k is not None for k in keys])
        self.genres = np.array([t["genre"] for t in tracks])

    def rows(self, R):
        R = np.atleast_1d(np.asarray(R, dtype=int))
        # key score
        d = np.abs(self.num[R][:, None] - self.num[None, :])
        d = np.minimum(d, 12 - d)
        same = self.letter_b[R][:, None] == self.letter_b[None, :]
        ks = np.where(same,
                      np.select([d == 0, d == 1, d == 2], [1.0, 0.9, 0.5], 0.0),
                      np.where(d == 0, 0.85, 0.0))
        unknown = ~(self.known[R][:, None] & self.known[None, :])
        ks = np.where(unknown, 0.3, ks)

        # bpm score
        b1 = self.bpm[R][:, None]
        bs = np.zeros((len(R), self.n))
        for mult, w in ((1.0, 1.0), (2.0, 0.7), (0.5, 0.7)):
            with np.errstate(divide="ignore", invalid="ignore"):
                diff = np.abs(b1 - self.bpm[None, :] * mult) / b1
            s = np.clip(1 - (diff - 0.02) / 0.06, 0, 1)
            s = np.where(diff <= 0.02, 1.0, s) * w
            bs = np.maximum(bs, np.nan_to_num(s))
        missing = (b1 == 0) | (self.bpm[None, :] == 0)
        bs = np.where(missing, 0.3, bs)

        score = ks * bs
        g = self.genres
        same_genre = (g[R][:, None] == g[None, :]) & (g[R][:, None] != "")
        score = score * (1 + self.genre_bonus * same_genre)
        score[np.arange(len(R)), R] = 0       # a track never matches itself
        return score

    def row(self, i):
        return self.rows([i])[0]


def score_matrix(tracks, genre_bonus=0.1):
    sc = Scorer(tracks, genre_bonus)
    return sc.rows(np.arange(sc.n))


def label(t):
    k = t["tonality"] or "?"
    return f'{t["artist"]} - {t["name"]}  [{k}, {t["bpm"]:.0f} BPM]'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--track", help="text to find in title/artist")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--export", help="CSV path: top-N matches for every track")
    args = ap.parse_args()

    args.xml = resolve_xml(args.xml)
    tracks = load_library(args.xml)
    if not tracks:
        sys.exit("No tracks found. Is this a Rekordbox XML export?")
    print(f"Loaded {len(tracks)} tracks")
    score = score_matrix(tracks)

    if args.track:
        q = args.track.lower()
        hits = [i for i, t in enumerate(tracks)
                if q in t["name"].lower() or q in t["artist"].lower()]
        if not hits:
            sys.exit("No track matches that text.")
        i = hits[0]
        if len(hits) > 1:
            print(f"{len(hits)} matches, using the first: {label(tracks[i])}")
        print(f"\nBest next tracks after: {label(tracks[i])}\n")
        for j in np.argsort(-score[i])[: args.top]:
            if score[i, j] <= 0:
                break
            print(f"  {score[i, j]:.2f}  {label(tracks[j])}")

    if args.export:
        with open(args.export, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["from_id", "from", "to_id", "to", "score"])
            for i in range(len(tracks)):
                for j in np.argsort(-score[i])[: args.top]:
                    if score[i, j] <= 0:
                        break
                    w.writerow([tracks[i]["id"], label(tracks[i]),
                                tracks[j]["id"], label(tracks[j]),
                                round(float(score[i, j]), 3)])
        print(f"Wrote {args.export}")


if __name__ == "__main__":
    main()
