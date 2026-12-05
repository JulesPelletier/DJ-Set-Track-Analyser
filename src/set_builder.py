#!/usr/bin/env python3
"""
set_builder.py - Build a whole DJ set from a starting track, using your Rekordbox library.

Needs rb_compat.py and transitions.py in the same folder, plus numpy.
Add --markers to get mix-in / mix-out times from the audio (also needs: python3 -m pip install librosa).

Run from the folder containing Database.xml (or pass its path as the first argument).

Examples:
  python3 src/set_builder.py --start "some title" --minutes 60 --markers
  python3 src/set_builder.py --start "some title" --minutes 60 --markers --versions 3
  python3 src/set_builder.py --start "some title" --minutes 60 --markers --report set.txt
  python3 src/set_builder.py --start "some title" --tracks 15 --xml-out set.xml
  python3 src/set_builder.py path/to/Database.xml --start "some title" --minutes 60

Each run is random unless you pass --seed (the seed used is printed, so you can reproduce a set).
"""
import argparse
import random
import sys
import xml.etree.ElementTree as ET

import numpy as np

import audiofiles
import src.transitions as transitions
from src.rb_compat import load_library, score_matrix, label, resolve_xml

DEFAULT_PLAY_FRACTION = 0.65   # you play ~65% of each track (35% is cut when mixing)
DEFAULT_SECONDS = 300          # used when a track has no duration


class Context:
    """Per-library arrays used when ranking what can follow a track."""

    def __init__(self, tracks):
        self.bpms = np.array([t["bpm"] for t in tracks], dtype=float)
        self.artists = np.array([t["artist"].strip().lower() for t in tracks])
        # one integer per Camelot key (-1 = unknown) so comparisons can be vectorised
        self.key_code = np.array(
            [(t["camelot"][0] * 2 + (t["camelot"][1] == "B")) if t["camelot"] else -1
             for t in tracks])


def next_scores(ctx, base_row, path, target_bpm, rng=None, variety=0.0, avoid=None):
    """Score every track as a possible next track after path[-1].
    base_row = key/BPM compatibility of path[-1] with each track.
    Excluded tracks get -inf. Higher is better."""
    n = len(base_row)
    row = base_row.astype(float).copy()
    if rng is not None and variety:
        row = row + rng.random(n) * variety * (base_row > 0)
    if avoid is not None:
        row = row - avoid
    prev = path[-1]

    # hard exclusions: already played, same artist as the previous track, incompatible
    row[path] = -np.inf
    row[(ctx.artists == ctx.artists[prev]) & (ctx.artists != "")] = -np.inf
    row[base_row <= 0] = -np.inf

    # soft: stay near the target BPM
    with np.errstate(invalid="ignore"):
        row = row - np.where(ctx.bpms > 0, 5.0 * np.abs(ctx.bpms - target_bpm) / target_bpm, 0.0)

    # soft: don't sit on the same key for several tracks
    last = ctx.key_code[path[-1]]
    if last >= 0:
        row[ctx.key_code == last] -= 0.15
    if len(path) >= 2:
        before = ctx.key_code[path[-2]]
        if before >= 0 and before != last:
            row[ctx.key_code == before] -= 0.05
    return row


def build_set(tracks, score, start, length=None, minutes=None, end_bpm=None,
              beam=30, branch=12, variety=0.1, seed=None, avoid=None,
              play_fraction=DEFAULT_PLAY_FRACTION):
    rng = np.random.default_rng(seed)
    n = len(tracks)
    if avoid is None:
        avoid = np.zeros(n)
    ctx = Context(tracks)
    bpms = ctx.bpms
    secs = [(t.get("seconds") or DEFAULT_SECONDS) * play_fraction for t in tracks]

    start_bpm = bpms[start] or 120.0
    end_bpm = end_bpm or start_bpm
    total = minutes * 60 if minutes else None
    if not total and not length:
        length = 12

    def is_done(path, elapsed):
        return elapsed >= total if total else len(path) >= length

    def progress(path, elapsed):
        if total:
            return min(1.0, elapsed / total)
        return min(1.0, len(path) / max(1, length - 1))

    beams = [(0.0, [start], secs[start])]
    finished = []   # (avg_score, path, elapsed, complete)

    def avg(cum, path):
        return cum / max(1, len(path) - 1)

    while beams:
        new = []
        for cum, path, elapsed in beams:
            if is_done(path, elapsed):
                finished.append((avg(cum, path), path, elapsed, True))
                continue
            prev = path[-1]
            target = start_bpm + (end_bpm - start_bpm) * progress(path, elapsed)
            row = next_scores(ctx, score[prev], path, target, rng, variety, avoid)

            order = [j for j in np.argsort(-row)[:branch] if np.isfinite(row[j])]
            if not order:
                finished.append((avg(cum, path), path, elapsed, False))
                continue
            for j in order:
                new.append((cum + row[j], path + [int(j)], elapsed + secs[j]))

        new.sort(key=lambda s: -avg(s[0], s[1]))
        beams = new[:beam]

    complete = [f for f in finished if f[3]] or finished
    return max(complete, key=lambda f: f[0])


# --- Audio-based markers ----------------------------------------------------
def analyse_tracks(path, tracks, cache):
    for i in path:
        if i not in cache:
            t = tracks[i]
            print(f"   analysing audio: {label(t)}")
            cache[i] = transitions.analyze_file(
                audiofiles.audio_path(t), t["bpm"], t.get("first_beat", 0.0))


def plan_set(path, tracks, infos, play_fraction):
    """Transition plans (None where audio analysis failed) and the real set length."""
    origin = 0.0                      # set clock at which the current track's file starts
    plans = []
    for k in range(len(path) - 1):
        i, j = path[k], path[k + 1]
        a, b = infos.get(i), infos.get(j)
        first_beat_j = tracks[j].get("first_beat", 0.0)
        if a and b:
            p = transitions.plan_transition(a, b)
            p["clock"] = origin + p["in_time"]
            plans.append(p)
            origin = p["clock"] - b["first_beat"]
        else:
            enter = origin + (tracks[i].get("seconds") or DEFAULT_SECONDS) * play_fraction
            plans.append(None)
            origin = enter - first_beat_j
    last = path[-1]
    dur = infos[last]["duration"] if infos.get(last) else (tracks[last].get("seconds") or DEFAULT_SECONDS)
    return plans, origin + dur


def write_playlist_xml(src, dst, sets):
    """Copy the Rekordbox XML and add playlists to it, importable via rekordbox xml."""
    tree = ET.parse(src)
    root = tree.getroot()
    playlists = root.find("PLAYLISTS")
    if playlists is None:
        playlists = ET.SubElement(root, "PLAYLISTS")
    top = playlists.find("NODE")
    if top is None:
        top = ET.SubElement(playlists, "NODE", {"Type": "0", "Name": "ROOT", "Count": "0"})
    for name, track_ids in sets:
        pl = ET.SubElement(top, "NODE", {"Name": name, "Type": "1", "KeyType": "0",
                                          "Entries": str(len(track_ids))})
        for tid in track_ids:
            ET.SubElement(pl, "TRACK", {"Key": str(tid)})
    top.set("Count", str(len(top.findall("NODE"))))
    tree.write(dst, encoding="UTF-8", xml_declaration=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--start", required=True, help="text in title/artist of the first track")
    ap.add_argument("--tracks", type=int, help="number of tracks in the set")
    ap.add_argument("--minutes", type=float, help="minimum set length in minutes")
    ap.add_argument("--play-fraction", type=float, default=DEFAULT_PLAY_FRACTION,
                    help="share of each track you actually play (0.65 = 35%% is cut). "
                         "Lower it to get a longer list of tracks for the same minutes")
    ap.add_argument("--end-bpm", type=float, help="drift the BPM toward this by the end")
    ap.add_argument("--versions", type=int, default=1, help="how many different sets to generate")
    ap.add_argument("--seed", type=int, help="fix the randomness to reproduce a result")
    ap.add_argument("--variety", type=float, default=0.1,
                    help="0 = always the top match, higher = more surprising picks")
    ap.add_argument("--diversity", type=float, default=0.3,
                    help="how strongly later versions avoid tracks used in earlier ones")
    ap.add_argument("--markers", action="store_true",
                    help="analyse the audio and print when to start/leave each transition")
    ap.add_argument("--music-folder", action="append",
                    help="folder with your music, used when a file is not where the XML says "
                         "(can be repeated)")
    ap.add_argument("--report", help="also save the output to this text file")
    ap.add_argument("--xml-out", help="write a copy of the XML containing the sets as playlists")
    args = ap.parse_args()
    if args.music_folder:
        audiofiles.configure(args.music_folder)

    out = []

    def emit(line=""):
        print(line)
        out.append(line)

    args.xml = resolve_xml(args.xml)
    tracks = load_library(args.xml)
    if not tracks:
        sys.exit("No tracks found. Is this a Rekordbox XML export?")
    q = args.start.lower()
    hits = [i for i, t in enumerate(tracks) if q in t["name"].lower() or q in t["artist"].lower()]
    if not hits:
        sys.exit("No track matches --start.")
    if len(hits) > 1:
        print("Several matches, using the first (be more specific to choose another):")
        for i in hits[:5]:
            print("   ", label(tracks[i]))
        print()
    start = hits[0]

    score = score_matrix(tracks)
    base_seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    emit(f"seed {base_seed}\n")

    used = np.zeros(len(tracks))
    infos = {}
    sets = []
    for v in range(args.versions):
        frac = args.play_fraction
        attempts = []
        for attempt in range(4):
            res = build_set(
                tracks, score, start, length=args.tracks, minutes=args.minutes,
                end_bpm=args.end_bpm, variety=args.variety, seed=base_seed + v,
                avoid=used * args.diversity, play_fraction=frac)
            if not (args.markers and args.minutes):
                attempts.append((res, frac, None))
                break
            analyse_tracks(res[1], tracks, infos)
            _, real = plan_set(res[1], tracks, infos, frac)
            attempts.append((res, frac, real))
            target = args.minutes * 60
            if target <= real <= target * 1.1:
                break
            # real mixes were shorter/longer than estimated: correct the estimate, retry
            frac = min(1.0, max(0.3, frac * real / res[2]))
        if attempts[-1][2] is None:
            (avg, path, elapsed, complete), frac, _ = attempts[-1]
        else:
            ok = [a for a in attempts if a[2] >= args.minutes * 60]
            (avg, path, elapsed, complete), frac, _ = (
                min(ok, key=lambda a: a[2]) if ok else max(attempts, key=lambda a: a[2]))
        used[path[1:]] += 1

        plans, real_total = (None, None)
        if args.markers:
            analyse_tracks(path, tracks, infos)
            plans, real_total = plan_set(path, tracks, infos, frac)
            length_txt = f"{real_total / 60:.0f} min measured from the audio"
        else:
            length_txt = (f"about {elapsed / 60:.0f} min, estimated by playing "
                          f"{frac:.0%} of each track")

        emit(f"=== Version {v + 1}: {len(path)} tracks, {length_txt} "
             f"(avg transition score {avg:.2f}) ===")
        for pos, i in enumerate(path):
            link = "" if pos == 0 else f"   <- {score[path[pos - 1], i]:.2f}"
            emit(f"{pos + 1:>2}. {label(tracks[i])}{link}")
            if plans and pos < len(plans):
                p = plans[pos]
                if p:
                    a = infos[i]
                    note = "" if a["clear_outro"] else " (no clear outro, using the last 16 bars)"
                    emit(f"      -> start next track at {transitions.fmt(p['in_time'])} "
                         f"(bar {p['in_bar'] + 1}), leave this one at "
                         f"{transitions.fmt(p['leave_time'])} (bar {p['leave_bar'] + 1}), "
                         f"{p['overlap']}-bar overlap; set clock {transitions.fmt(p['clock'])}{note}")
                else:
                    emit("      -> no audio analysis for this transition (see the '!' lines above for the reason)")
        if args.minutes and real_total is not None and real_total < args.minutes * 60:
            emit(f"   Warning: measured length is {real_total / 60:.0f} min, below the "
                 f"{args.minutes:.0f} min target. Try --play-fraction 0.5 or a larger library.")
        if not complete:
            emit("   (ran out of compatible tracks before the target length; "
                 "try another seed or a larger library)")
        emit()
        sets.append((f"Set v{v + 1} from {tracks[start]['name']}",
                     [tracks[i]["id"] for i in path]))

    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        print(f"Wrote {args.report}")
    if args.xml_out:
        write_playlist_xml(args.xml, args.xml_out, sets)
        print(f"Wrote {args.xml_out} ({len(sets)} playlist(s))")


if __name__ == "__main__":
    main()
