#!/usr/bin/env python3
"""
vibes.py - Classify every track in your Rekordbox library by vibe (chill, bouncy, hard...).

  python3 src/vibes.py                  analyse everything (resumes where it stopped)
  python3 src/vibes.py --limit 20       try it on the first 20 tracks only
  python3 src/vibes.py --show hard      list the tracks labelled "hard" (from the saved analysis)
  python3 src/vibes.py --jobs 4         analyse 4 tracks at the same time (default: CPU count - 1)
  python3 src/vibes.py --refresh        throw away the saved analysis and start again
  python3 src/vibes.py --folders        rebuild the vibe folders from the existing vibes.csv (no analysis)

Everything is written to the Classification/ folder of the project:

  Classification/vibes.csv           one line per track, with its vibe, tags and scores
  Classification/chill/chill.txt     one folder per vibe, with a text file listing its tracks
  Classification/deep/deep.txt       (the tracks whose MAIN vibe it is, slowest BPM first)
  ...
  Classification/vibes_failed.csv    tracks that could not be analysed, with the reason
  Classification/vibes_cache.json    saved measurements, so a second run only does the new tracks

Needs numpy; the other scripts it uses are in src/ next to it.
Reading audio needs:  python3 -m pip install librosa

HOW IT WORKS
Each track is described by a few numbers measured from the middle of the audio (skipping
intro/outro): loudness, bass weight, brightness, noisiness, how busy the percussion is, and
how much the rhythm "bounces" (off-beat hits and a moving bassline between the kicks).
These are turned into 5 scores from 0 to 100, RELATIVE TO YOUR OWN LIBRARY (100 = among the
most ... in your collection), and the scores are turned into labels:

  energy      how intense the track feels (loud, bassy, busy, fast)
  hardness    how aggressive (bright, noisy, distorted, fast)
  brightness  dark (0) to bright (100)
  tonal       noisy/percussive (0) to melodic/tonal (100)
  bounce      straight kick (0) to off-beat, rolling groove (100)

  chill     low energy, soft
  deep      mid-low energy, dark and smooth
  bouncy    strong off-beat groove, not too hard
  driving   high energy, steady straight rhythm
  hard      aggressive and intense
  dark      dark tone with real weight
  melodic   tonal and bright
  groovy    nothing stands out (the neutral label)

A track gets one main vibe plus up to 2 extra tags. Because scores are relative, "hard" means
"harder than most of YOUR tracks". The rules are at the top of this file (RULES): edit them
or ask me to adapt them to your own list of genres and categories.
"""
import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from types import SimpleNamespace

import numpy as np

import audiofiles
import paths
import src.transitions as transitions
from src.rb_compat import label, load_library, resolve_xml

OUT_DIR = paths.CLASSIFICATION_DIR
CACHE_PATH = os.path.join(OUT_DIR, "vibes_cache.json")
CSV_PATH = os.path.join(OUT_DIR, "vibes.csv")
JSON_PATH = os.path.join(OUT_DIR, "vibes.json")
FAILED_PATH = os.path.join(OUT_DIR, "vibes_failed.csv")
LEGACY_CACHE = os.path.join(paths.ROOT, "vibes_cache.json")      # where older versions kept it
FEATURE_VERSION = 2      # bump when the measurements change, so old saved results are redone
REQUIRED = ("rms_db", "low_ratio", "onset_rate", "bpm", "centroid", "flatness", "hf_ratio",
            "zcr", "offbeat", "bass_off")

SR = 22050
N_FFT = 1024
HOP = 256
ANALYSE_SECONDS = 150      # length of the slice taken from the middle of each track


# --- The taxonomy: edit these rules to change what the labels mean ---------------------
def ramp(x, a, b):
    """0 at a, 1 at b (works when a > b too), clipped in between."""
    return float(np.clip((x - a) / (b - a), 0.0, 1.0))


RULES = {
    "chill":   lambda d: ramp(d.energy, 55, 25) * ramp(d.hardness, 65, 40),
    "deep":    lambda d: (ramp(d.energy, 20, 40) * ramp(d.energy, 75, 55)
                          * ramp(d.brightness, 55, 35) * ramp(d.hardness, 60, 35)
                          * ramp(d.bounce, 85, 60)),            # strongly off-beat tracks are "bouncy"
    "bouncy":  lambda d: ramp(d.bounce, 50, 70) * ramp(d.energy, 15, 35) * ramp(d.hardness, 80, 60),
    "driving": lambda d: ramp(d.energy, 50, 70) * ramp(d.bounce, 75, 55) * ramp(d.hardness, 80, 60),
    "hard":    lambda d: ramp(d.hardness, 60, 80) * ramp(d.energy, 45, 65),
    "dark":    lambda d: ramp(d.brightness, 40, 20) * ramp(d.energy, 35, 55),
    "melodic": lambda d: ramp(d.tonal, 60, 80) * ramp(d.brightness, 45, 65) * ramp(d.energy, 30, 50),
}
MAIN = ("chill", "deep", "bouncy", "driving", "hard")   # groove / energy: can be the main vibe
# dark and melodic describe the sound, so they are normally tags; they only become the
# main vibe when none of the labels above fits
NEUTRAL = "groovy"
MIN_MAIN = 0.2      # below this, no rule really fits: the track is "groovy"
MIN_TAG = 0.5       # other labels at least this strong become tags
MAX_TAGS = 2


# --- Feature extraction (numpy only; librosa is used just to read the file) ------------
def stft_mag(y):
    n = 1 + (len(y) - N_FFT) // HOP
    win = np.hanning(N_FFT).astype(np.float32)
    out = np.empty((n, N_FFT // 2 + 1), dtype=np.float32)
    for a in range(0, n, 1500):                       # chunks keep memory small
        b = min(n, a + 1500)
        idx = np.arange(N_FFT)[None, :] + HOP * np.arange(a, b)[:, None]
        out[a:b] = np.abs(np.fft.rfft(y[idx] * win, axis=1))
    return out


def _sample_env(env, positions):
    """Largest value within +-1 frame of each (fractional) frame position."""
    idx = np.round(positions).astype(int)
    ok = (idx >= 1) & (idx < len(env) - 1)
    idx = idx[ok]
    return np.maximum.reduce([env[idx - 1], env[idx], env[idx + 1]]), ok


def features_from_samples(y, sr, bpm, phase):
    """Numbers describing a stretch of audio. phase = time (s) of the first beat inside y."""
    y = np.asarray(y, dtype=np.float32)
    if len(y) < sr * 20:
        raise ValueError("track too short to analyse")
    if float(np.sqrt(np.mean(y.astype(np.float64) ** 2))) < 1e-4:     # about -80 dB
        raise ValueError("the audio is silent")
    dur = len(y) / sr
    mag = stft_mag(y)
    freqs = np.fft.rfftfreq(N_FFT, 1.0 / sr)
    power = mag.astype(np.float64) ** 2
    total = power.sum() + 1e-12

    f = {}
    f["rms_db"] = float(20 * np.log10(np.sqrt(np.mean(y.astype(np.float64) ** 2)) + 1e-9))
    f["low_ratio"] = float(power[:, freqs <= 120].sum() / total)
    f["hf_ratio"] = float(power[:, freqs >= 5000].sum() / total)
    m = mag.astype(np.float64)
    f["centroid"] = float(np.mean((freqs * m).sum(1) / (m.sum(1) + 1e-9)))
    band = (freqs >= 100) & (freqs <= 8000)
    mb = m[:, band] + 1e-9
    f["flatness"] = float(np.mean(np.exp(np.mean(np.log(mb), 1)) / np.mean(mb, 1)))
    f["zcr"] = float(np.mean(np.abs(np.diff(np.signbit(y).astype(np.int8)))))

    # onset strength: how much new energy appears from frame to frame
    s = np.log1p(10 * m)
    env = np.maximum(np.diff(s, axis=0), 0).sum(1)
    env = env / (env.mean() + 1e-9)
    thr = env.mean() + 0.6 * env.std()
    peaks = (env[1:-1] > env[:-2]) & (env[1:-1] >= env[2:]) & (env[1:-1] > thr)
    f["onset_rate"] = float(peaks.sum() / dur)

    # where in the beat do the hits fall? 0 = on the beat, .5 = off-beat, .25/.75 = 16ths
    fr = sr / HOP
    beat = 60.0 / bpm * fr                      # frames per beat
    n_beats = int((len(env) - 4) / beat) - 1
    f["p0"] = f["p1"] = f["p2"] = f["p3"] = 1.0
    f["offbeat"] = 1.0
    f["bass_off"] = 0.0
    if bpm and bpm > 0 and n_beats >= 16:
        starts = (phase * fr + beat * np.arange(n_beats)) - (N_FFT / 2) / HOP - 1
        prof = []
        for q in (0.0, 0.25, 0.5, 0.75):
            v, ok = _sample_env(env, starts + q * beat)
            prof.append(float(v.mean()))
        prof = np.array(prof) / (np.mean(prof) + 1e-9)
        f["p0"], f["p1"], f["p2"], f["p3"] = (float(x) for x in prof)
        f["offbeat"] = float((prof[1] + prof[2] + prof[3]) / (3 * prof[0] + 1e-9))

        # bass level halfway between two beats, compared with the level on the beat:
        # high = off-beat / rolling bassline, low = bass only comes with the kick
        bass_band = (freqs >= 40) & (freqs <= 200)
        bass = np.sqrt(power[:, bass_band].sum(1))
        pos8 = []
        for q in range(8):
            t = starts + q * beat / 8 + 1            # undo the -1 used for the onset envelope
            idx = np.round(t).astype(int)
            idx = idx[(idx >= 0) & (idx < len(bass))]
            pos8.append(float(bass[idx].mean()))
        f["bass_off"] = float(min(2.0, pos8[4] / (pos8[0] + 1e-9)))
    f["bpm"] = float(bpm or 0)
    return f


def load_audio(path):
    import warnings
    import librosa
    with warnings.catch_warnings():
        # librosa warns when it switches readers (e.g. for mp3/m4a); the audio still loads fine
        warnings.simplefilter("ignore", UserWarning)
        warnings.simplefilter("ignore", FutureWarning)
        return librosa.load(path, sr=SR, mono=True)


def extract_features(path, bpm, first_beat):
    if audiofiles.is_protected(path):
        raise ValueError("protected Apple Music file (DRM): it cannot be analysed")
    y, sr = load_audio(path)
    dur = len(y) / sr
    seg = ANALYSE_SECONDS
    if dur > seg * 1.3:                              # long track: take the middle
        start = (dur - seg) / 2
    elif dur > 90:                                   # shorter: just trim intro and outro
        start, seg = dur * 0.15, dur * 0.7
    else:
        start, seg = 0.0, dur
    a = int(start * sr)
    y = y[a:a + int(seg * sr)]
    beat_len = 60.0 / bpm if bpm else 1.0
    phase = (first_beat - start) % beat_len          # first beat inside the slice
    return features_from_samples(y, sr, bpm, phase)


def _worker(job):
    i, path, bpm, first_beat = job
    t0 = time.time()
    try:
        feats = extract_features(path, bpm, first_beat)
        bad = [k for k, v in feats.items() if not np.isfinite(v)]
        if bad:
            raise ValueError("unusable measurement (" + ", ".join(bad) + "): silent or damaged audio?")
        return i, feats, None, time.time() - t0
    except ImportError:
        return i, None, "librosa is not installed (python3 -m pip install librosa)", 0.0
    except Exception as exc:
        return i, None, f"{type(exc).__name__}: {exc}", time.time() - t0


def run_jobs(jobs, workers, record):
    """Analyse every job, calling record(result) as each finishes. One bad file never stops the
    others: errors are reported per track, and if a file crashes its worker process, the tracks
    left over are retried one at a time, each in its own process, so only the culprit fails."""
    pending = {j[0]: j for j in jobs}

    def finish(res):
        pending.pop(res[0], None)
        try:
            record(res)
        except Exception as exc:                      # never let reporting stop the run
            print(f"   (warning: could not record track {res[0]}: {type(exc).__name__}: {exc})")

    try:
        with ProcessPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = {pool.submit(_worker, j): j for j in jobs}
            for fut in as_completed(futs):
                try:
                    finish(fut.result())
                except BrokenProcessPool:
                    continue                          # a worker died: leftovers are handled below
                except Exception as exc:
                    finish((futs[fut][0], None, f"{type(exc).__name__}: {exc}", 0.0))
    except BrokenProcessPool:
        pass

    if pending:
        print(f"A worker crashed (probably a damaged audio file). "
              f"Checking the remaining {len(pending)} track(s) one at a time...")
        for j in list(pending.values()):
            try:
                with ProcessPoolExecutor(max_workers=1) as pool:
                    res = pool.submit(_worker, j).result()
            except BrokenProcessPool:
                res = (j[0], None, "the audio decoder crashed on this file (damaged file?)", 0.0)
            except Exception as exc:
                res = (j[0], None, f"{type(exc).__name__}: {exc}", 0.0)
            finish(res)


# --- Classification -----------------------------------------------------------------
def pct(values):
    """Percentile rank 0..100 of each value within the list."""
    a = np.asarray(values, dtype=float)
    if len(a) < 2:
        return np.full(len(a), 50.0)
    return a.argsort().argsort() / (len(a) - 1) * 100.0


def classify(feats):
    """feats: list of feature dicts. Returns a list of dicts with scores, vibe and tags."""
    col = lambda k: [f[k] for f in feats]
    P = {k: pct(col(k)) for k in
         ("rms_db", "low_ratio", "onset_rate", "bpm", "centroid", "flatness", "hf_ratio",
          "zcr", "offbeat", "bass_off")}
    energy = 0.35 * P["rms_db"] + 0.25 * P["onset_rate"] + 0.20 * P["low_ratio"] + 0.20 * P["bpm"]
    hardness = (0.25 * P["centroid"] + 0.20 * P["flatness"] + 0.15 * P["hf_ratio"]
                + 0.15 * P["zcr"] + 0.15 * P["bpm"] + 0.10 * P["rms_db"])
    brightness = P["centroid"]
    tonal = 100 - P["flatness"]
    bounce = 0.35 * P["offbeat"] + 0.65 * P["bass_off"]

    out = []
    for i in range(len(feats)):
        d = SimpleNamespace(energy=float(energy[i]), hardness=float(hardness[i]),
                            brightness=float(brightness[i]), tonal=float(tonal[i]),
                            bounce=float(bounce[i]))
        member = {name: rule(d) for name, rule in RULES.items()}
        main = max(MAIN, key=member.get)
        if member[main] < MIN_MAIN:
            main = max(member, key=member.get)
        vibe = main if member[main] >= MIN_MAIN else NEUTRAL
        tags = [k for k, v in sorted(member.items(), key=lambda kv: -kv[1])
                if k != vibe and v >= MIN_TAG][:MAX_TAGS]
        out.append({"vibe": vibe, "tags": tags,
                    "energy": round(d.energy), "hardness": round(d.hardness),
                    "brightness": round(d.brightness), "tonal": round(d.tonal),
                    "bounce": round(d.bounce)})
    return out


# --- Cache + main -------------------------------------------------------------------
def file_stamp(path):
    try:
        st = os.stat(path)
        return [st.st_size, int(st.st_mtime)]
    except OSError:
        return None


def load_cache():
    for path in (CACHE_PATH, LEGACY_CACHE):          # an old cache next to the scripts is reused
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            continue            # missing or damaged saved progress: try the next one, or start again
    return {}


def usable(entry):
    """Is this saved analysis complete and from the current version of the measurements?"""
    if not isinstance(entry, dict) or entry.get("v") != FEATURE_VERSION:
        return False
    feats = entry.get("features")
    return isinstance(feats, dict) and all(isinstance(feats.get(k), (int, float)) for k in REQUIRED)


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cache, fh)
    os.replace(tmp, CACHE_PATH)


def _safe(name):
    """A vibe as a folder name (no slashes or odd characters)."""
    return "".join(c for c in name if c.isalnum() or c in " _-").strip() or "other"


def write_vibe_folders(rows, out_dir):
    """One folder per main vibe, each holding <vibe>.txt that lists its tracks.

    rows: dicts with the columns of vibes.csv. Old files written by this function are replaced,
    so a vibe that no longer has any track does not leave a stale folder behind.
    Returns {vibe: number of tracks}."""
    os.makedirs(out_dir, exist_ok=True)
    for entry in os.listdir(out_dir):                # remove what an earlier run wrote (and only that)
        d = os.path.join(out_dir, entry)
        f = os.path.join(d, entry + ".txt")
        if os.path.isdir(d) and os.path.isfile(f):
            os.remove(f)
            try:
                os.rmdir(d)
            except OSError:
                pass                                 # the folder holds something else: leave it

    groups = {}
    for r in rows:
        groups.setdefault(r["vibe"], []).append(r)

    def bpm_of(r):
        try:
            return float(r["bpm"])
        except (TypeError, ValueError):
            return 0.0

    for vibe, items in groups.items():
        folder = os.path.join(out_dir, _safe(vibe))
        os.makedirs(folder, exist_ok=True)
        items.sort(key=lambda r: (bpm_of(r), r["artist"].lower(), r["name"].lower()))
        with open(os.path.join(folder, _safe(vibe) + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(f"{vibe.upper()} - {len(items)} track(s), slowest BPM first\n")
            fh.write("Artist - Title  [key, BPM]  +tags    (from vibes.csv)\n\n")
            for r in items:
                tags = (" +" + r["tags"].replace(" ", " +")) if r.get("tags") else ""
                fh.write(f'{r["artist"]} - {r["name"]}  [{r["key"] or "?"}, {bpm_of(r):.0f}]{tags}\n')
    return {v: len(i) for v, i in groups.items()}


def main():
    ap = argparse.ArgumentParser(description="Classify the vibe of each track in your library.")
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--limit", type=int, help="only the first N tracks")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--refresh", action="store_true", help="ignore the saved analysis")
    ap.add_argument("--show", metavar="VIBE", help="list tracks with this vibe (no new analysis)")
    ap.add_argument("--out", default=CSV_PATH, help="CSV file to write (default: Classification/vibes.csv)")
    ap.add_argument("--folders", action="store_true",
                    help="only rebuild the vibe folders from the existing vibes.csv (no analysis)")
    ap.add_argument("--music-folder", action="append",
                    help="folder with your music, used when a file is not where the XML says "
                         "(can be repeated)")
    args = ap.parse_args()
    if args.music_folder:
        audiofiles.configure(args.music_folder)

    if args.folders:
        try:
            with open(args.out, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        except OSError:
            sys.exit(f"{args.out} not found. Run python3 src/vibes.py first.")
        counts = write_vibe_folders(rows, os.path.dirname(os.path.abspath(args.out)))
        print("Rebuilt the vibe folders: " + ", ".join(f"{v} {n}" for v, n in counts.items()))
        return

    tracks = load_library(resolve_xml(args.xml))
    if args.limit:
        tracks = tracks[:args.limit]
    print(f"{len(tracks)} tracks in the library")

    cache = {} if args.refresh else load_cache()
    paths = [audiofiles.audio_path(t) for t in tracks]
    stamps = [file_stamp(p) for p in paths]

    todo = []
    for i, t in enumerate(tracks):
        c = cache.get(paths[i])
        fresh = usable(c) and stamps[i] and c.get("stamp") == stamps[i] and c.get("bpm") == t["bpm"]
        if not fresh:
            todo.append(i)
    if args.show:
        todo = []                                    # --show only reads what is already saved

    failures = {}
    if todo:
        print(f"Analysing {len(todo)} track(s) with {args.jobs} worker(s). "
              f"This takes a few seconds per track; you can stop with Ctrl+C and resume later.")
        jobs = [(i, paths[i], tracks[i]["bpm"], tracks[i].get("first_beat", 0.0)) for i in todo]
        done = 0

        def record(res):
            nonlocal done
            i, feats, err, secs = res
            done += 1
            if feats is None:
                failures[i] = err
                print(f"[{done}/{len(todo)}] FAILED {label(tracks[i])}: {err}")
                return
            cache[paths[i]] = {"v": FEATURE_VERSION, "stamp": stamps[i], "bpm": tracks[i]["bpm"],
                               "features": feats}
            print(f"[{done}/{len(todo)}] {label(tracks[i])}  ({secs:.1f}s)")
            if done % 10 == 0:
                save_cache(cache)

        try:
            run_jobs(jobs, args.jobs, record)
        except KeyboardInterrupt:
            print("\nStopped. Progress is saved; run the same command to continue.")
        save_cache(cache)

    # classify every track that has features
    ready = [i for i in range(len(tracks)) if usable(cache.get(paths[i]))]
    if len(ready) < 2:
        sys.exit("Not enough analysed tracks to classify. See the messages above.")
    if len(ready) < 20:
        print("Note: with fewer than 20 tracks the labels are rough, because every score is "
              "relative to the rest of the library.")
    results = classify([cache[paths[i]]["features"] for i in ready])
    by_idx = dict(zip(ready, results))

    if args.show:
        wanted = args.show.lower()
        rows = [(i, r) for i, r in by_idx.items() if r["vibe"] == wanted or wanted in r["tags"]]
        rows.sort(key=lambda x: -x[1]["energy"])
        print(f"\n{len(rows)} track(s) with vibe '{wanted}' (main or tag), most energetic first:\n")
        for i, r in rows:
            tag = f" +{','.join(r['tags'])}" if r["tags"] else ""
            print(f"  {label(tracks[i])}   {r['vibe']}{tag}")
        return

    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    header = ["id", "artist", "name", "bpm", "key", "rekordbox_genre", "vibe", "tags",
              "energy", "hardness", "brightness", "tonal", "bounce"]
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for i, r in by_idx.items():
            t = tracks[i]
            w.writerow([t["id"], t["artist"], t["name"], round(t["bpm"], 1), t["tonality"],
                        t["genre"], r["vibe"], " ".join(r["tags"]), r["energy"], r["hardness"],
                        r["brightness"], r["tonal"], r["bounce"]])
    with open(args.out, newline="", encoding="utf-8") as fh:      # the folders are built from the CSV itself
        write_vibe_folders(list(csv.DictReader(fh)), out_dir)
    with open(os.path.join(out_dir, "vibes.json"), "w", encoding="utf-8") as fh:
        json.dump({tracks[i]["id"]: r for i, r in by_idx.items()}, fh)

    counts = {}
    for r in results:
        counts[r["vibe"]] = counts.get(r["vibe"], 0) + 1
    print(f"\nVibes across {len(results)} tracks:")
    for vibe, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        ex = [label(tracks[i]) for i, r in by_idx.items() if r["vibe"] == vibe][:3]
        print(f"  {vibe:<8} {n:>4}   e.g. " + " | ".join(ex))
    print(f"\nWrote {args.out} and one folder per vibe in {out_dir}")
    failed_path = os.path.join(out_dir, "vibes_failed.csv")
    if failures:
        with open(failed_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["artist", "name", "file", "reason"])
            for i, err in failures.items():
                w.writerow([tracks[i]["artist"], tracks[i]["name"], paths[i], err])
        print(f"\n{len(failures)} track(s) were skipped (the rest were not affected). "
              f"Full list with reasons: {failed_path}")
        for i, err in list(failures.items())[:5]:
            print(f"  {label(tracks[i])}: {err}")
        if len(failures) > 5:
            print(f"  ... and {len(failures) - 5} more")
    elif os.path.exists(failed_path):
        os.remove(failed_path)


if __name__ == "__main__":
    main()
