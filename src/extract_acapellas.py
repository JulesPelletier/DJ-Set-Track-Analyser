#!/usr/bin/env python3
"""
extract_acapellas.py - pull the vocals out of every track in a folder.

Give it a folder of tracks and it creates one acapella per track, named
"<original name> (Acapella).wav", in the Acapellas/ folder of the project (so nothing is written
into your Music library). The acapellas keep the full length of the original, so they stay in
time with it (same beatgrid in Rekordbox/Serato).

With no folder given it uses your Music folder (see audiofiles.py) and looks in its subfolders.

It uses audio-separator, which runs the same vocal-isolation models as Ultimate Vocal
Remover (UVR). The default model is BS-Roformer, one of the best for vocals.

Requirements
  - Python 3.10+
  - ffmpeg on your PATH        (macOS: brew install ffmpeg | Windows: winget install ffmpeg)
  - pip install "audio-separator[cpu]"     # Mac (uses Apple Silicon acceleration) or no GPU
    pip install "audio-separator[gpu]"     # Windows/Linux with an NVIDIA graphics card

Usage
  python3 src/extract_acapellas.py                                  # your whole Music folder
  python3 src/extract_acapellas.py "/path/to/tracks"
  python3 src/extract_acapellas.py "/path/to/tracks" --instrumentals  # also save instrumentals
  python3 src/extract_acapellas.py "/path/to/tracks" --format mp3 --recursive

The first run downloads the model (a few hundred MB). Expect roughly 30 s - 2 min per
track on a recent Mac or a GPU, and several minutes per track on an older CPU-only machine.
Tracks already done are skipped, so you can stop and restart at any time.
Tracks where almost no vocals are found go to Acapellas/_no_vocals so they don't clutter
the main folder. Instrumentals (with --instrumentals) go to the Instrumentals/ folder of the project.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import audiofiles
import paths

AUDIO_EXTS = {".mp3", ".wav", ".flac", ".aiff", ".aif", ".m4a", ".aac", ".ogg", ".opus", ".alac"}
DEFAULT_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"


def find_tracks(folder: Path, recursive: bool, skip: list[Path]) -> list[Path]:
    pattern = "**/*" if recursive else "*"
    tracks = []
    for p in sorted(folder.glob(pattern)):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS or p.name.startswith("."):
            continue
        if any(s in p.parents for s in skip):  # don't re-process our own output
            continue
        tracks.append(p)
    return tracks


def mean_volume_db(path: Path) -> float | None:
    """Average loudness of a file in dB, via ffmpeg's volumedetect filter."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True)
    return parse_mean_volume(r.stderr)


def parse_mean_volume(ffmpeg_output: str) -> float | None:
    m = re.search(r"mean_volume:\s*(-?[\d.]+|-inf)\s*dB", ffmpeg_output)
    if not m:
        return None
    return float("-inf") if m.group(1) == "-inf" else float(m.group(1))


def pick_stem(files: list[Path], stem: str) -> Path | None:
    for f in files:
        if f"({stem.lower()})" in f.name.lower() or f"_{stem.lower()}" in f.name.lower():
            return f
    return None


def fmt_duration(s: float) -> str:
    m, s = divmod(int(s), 60)
    return f"{m}m{s:02d}s" if m else f"{s}s"


def unique_stems(tracks: list[Path]) -> dict[Path, str]:
    """File name (without extension) of each track. Two tracks with the same name in different
    folders (e.g. two "01 Intro") must not overwrite each other or be taken for "already done":
    those get their folder name added."""
    count = {}
    for t in tracks:
        count[t.stem] = count.get(t.stem, 0) + 1
    return {t: (t.stem if count[t.stem] == 1 else f"{t.stem} [{t.parent.name}]") for t in tracks}


def acapella_file(out: Path, stem: str, ext: str) -> Path:
    return out / f"{stem} (Acapella).{ext}"


def is_done(out: Path, stem: str, ext: str) -> bool:
    target = acapella_file(out, stem, ext)
    return target.exists() or (out / "_no_vocals" / target.name).exists()


def extract(items, out: Path, inst_dir: Path, ext="wav", model=DEFAULT_MODEL, instrumentals=False,
            silence_db=-42.0, overwrite=False, log=print, progress=None, cancelled=lambda: False) -> dict:
    """Extract the acapella of each (track_path, stem) in items. Used by the command line and the app.

    Returns {"done", "failed", "silent", "skipped", "cancelled", "out"}. Tracks already done are
    skipped, a failing track is reported and the next one goes on."""
    ext = ext.lower()
    items = [(Path(t), stem) for t, stem in items]
    todo = [(t, stem) for t, stem in items if overwrite or not is_done(out, stem, ext)]
    result = {"done": 0, "failed": 0, "silent": 0, "skipped": len(items) - len(todo),
              "cancelled": False, "out": str(out)}
    log(f"{len(items)} track(s) selected, {result['skipped']} already done, {len(todo)} to process.")
    if not todo:
        return result
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg not found on PATH - install it first (macOS: brew install ffmpeg)")
    try:
        from audio_separator.separator import Separator
    except ImportError:
        raise RuntimeError('audio-separator is missing. Install it with:  pip install "audio-separator[cpu]"')

    no_vocals = out / "_no_vocals"
    out.mkdir(parents=True, exist_ok=True)
    if instrumentals:
        inst_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        separator = Separator(output_dir=str(tmp), output_format=ext.upper(),
                              output_single_stem=None if instrumentals else "Vocals")
        log(f"Loading model {model} (downloaded on first run) ...")
        separator.load_model(model_filename=model)

        start_all = time.time()
        for i, (track, stem) in enumerate(todo, 1):
            if cancelled():
                result["cancelled"] = True
                log("Cancelled.")
                break
            log(f"\n[{i}/{len(todo)}] {track.name}")
            if progress:
                progress(i - 1, len(todo), track.name)
            t0 = time.time()
            work = tmp / f"job_{i}"
            work.mkdir()
            separator.output_dir = str(work)
            if hasattr(separator, "model_instance") and separator.model_instance is not None:
                separator.model_instance.output_dir = str(work)  # some versions cache it on the model
            try:
                separator.separate(str(track))
                produced = [f for f in work.rglob("*") if f.is_file()]
                if not produced:  # older versions ignore the per-job folder
                    produced = [f for f in tmp.glob("*") if f.is_file()]
                vocals = pick_stem(produced, "Vocals")
                if not vocals:
                    raise RuntimeError(f"no vocals file in output: {[f.name for f in produced]}")

                vol = mean_volume_db(vocals)
                dest = acapella_file(out, stem, ext)
                if vol is not None and vol < silence_db:
                    no_vocals.mkdir(exist_ok=True)
                    dest = no_vocals / dest.name
                    result["silent"] += 1
                    log(f"    almost no vocals (mean {vol:.0f} dB) -> {no_vocals.name}/")
                shutil.move(str(vocals), dest)

                if instrumentals:
                    inst = pick_stem(produced, "Instrumental")
                    if inst:
                        shutil.move(str(inst), inst_dir / f"{stem} (Instrumental).{ext}")
                for f in produced:
                    f.unlink(missing_ok=True)
                result["done"] += 1
                log(f"    saved {dest.name}  ({fmt_duration(time.time() - t0)})")
            except Exception as e:
                result["failed"] += 1
                log(f"    FAILED: {e}")
            finally:
                shutil.rmtree(work, ignore_errors=True)
            if progress:
                progress(i, len(todo), track.name)

    silent_note = f" ({result['silent']} with almost no vocals)" if result["silent"] else ""
    log(f"\nDone in {fmt_duration(time.time() - start_all)}: {result['done']} extracted"
        f"{silent_note}, {result['failed']} failed.")
    log(f"Acapellas are in {out}")
    return result


def main():
    p = argparse.ArgumentParser(description="Extract acapellas from every track in a folder.")
    p.add_argument("folder", nargs="?", help="folder containing your tracks (default: your Music folder)")
    p.add_argument("--out", help="output folder (default: the Acapellas folder of the project)")
    p.add_argument("--instrumentals", action="store_true",
                   help="also save instrumentals in the Instrumentals folder of the project")
    p.add_argument("--format", default="wav", choices=["wav", "flac", "mp3", "aiff"], help="output format (default wav)")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"separation model (default {DEFAULT_MODEL})")
    p.add_argument("--recursive", action="store_true", help="also look in subfolders")
    p.add_argument("--silence-db", type=float, default=-42.0,
                   help="acapellas quieter than this on average go to _no_vocals (default -42 dB)")
    p.add_argument("--overwrite", action="store_true", help="redo tracks that already have an acapella")
    args = p.parse_args()

    if args.folder:
        folder = Path(args.folder).expanduser().resolve()
    else:                                    # no folder given: your Music folder, with its subfolders
        found = audiofiles.locator().folders
        if not found:
            sys.exit("Give the folder with your tracks, e.g.  python3 src/extract_acapellas.py \"/path/to/tracks\"\n"
                     + audiofiles.describe_folders())
        folder = Path(found[0])
        args.recursive = True
    if not folder.is_dir():
        sys.exit(f"Folder not found: {folder}")
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found on PATH - install it first (see the top of this script)")
    try:
        import audio_separator  # noqa: F401
    except ImportError:
        sys.exit('audio-separator is missing. Install it with:  pip install "audio-separator[cpu]"')

    out = Path(args.out).expanduser().resolve() if args.out else Path(paths.ACAPELLAS_DIR)
    inst_dir = Path(paths.INSTRUMENTALS_DIR)
    tracks = find_tracks(folder, args.recursive, skip=[out, inst_dir])
    if not tracks:
        sys.exit(f"No audio files found in {folder}")
    names = unique_stems(tracks)
    extract([(t, names[t]) for t in tracks], out, inst_dir, ext=args.format, model=args.model,
            instrumentals=args.instrumentals, silence_db=args.silence_db, overwrite=args.overwrite)


if __name__ == "__main__":
    main()
