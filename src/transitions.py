"""
transitions.py - Find where to mix, from the audio itself.

For each track it measures the energy bar by bar (using your Rekordbox beatgrid)
and finds:
  * the INTRO  : bars before the track reaches full energy (where the "drop" hits)
  * the OUTRO  : the bar where full energy ends and the track winds down

Then, for a pair A -> B, it suggests starting B when A's outro begins, so B's intro
plays over A's outro and B's drop lands as A leaves. All points are snapped to
8-bar phrase boundaries counted from the first beat of the Rekordbox beatgrid.

Needs numpy, plus librosa (python3 -m pip install librosa) to read audio files.
"""
import re
from urllib.parse import unquote

import numpy as np

SR = 22050
FULL = 0.75          # relative energy that counts as "full energy"
MAX_OVERLAP = 32     # bars


def _snap(x, step=8):
    return int(round(x / step)) * step


def location_to_path(loc):
    """Rekordbox 'file://localhost/Users/me/x.mp3' -> '/Users/me/x.mp3'."""
    if not loc:
        return ""
    p = loc
    if p.startswith("file://"):
        p = unquote(p[len("file://"):])
        if p.startswith("localhost"):
            p = p[len("localhost"):]
        if re.match(r"^/[A-Za-z]:", p):   # Windows: /C:/Music/x.mp3
            p = p[1:]
    return p


def analyze_samples(y, sr, bpm, first_beat=0.0):
    """Return a dict describing the track's structure, or None if it can't be analysed."""
    if not bpm or bpm <= 0:
        return None
    bar = 4 * 60.0 / bpm
    duration = len(y) / sr
    n_bars = int((duration - first_beat) / bar)
    if n_bars < 16:
        return None

    rms, low = [], []
    for b in range(n_bars):
        a = int((first_beat + b * bar) * sr)
        e = int((first_beat + (b + 1) * bar) * sr)
        seg = y[a:e]
        rms.append(np.sqrt(np.mean(seg ** 2)))
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        freqs = np.fft.rfftfreq(len(seg), 1 / sr)
        band = (freqs >= 30) & (freqs <= 150)          # kick / bass region
        low.append(np.sqrt(np.mean(spec[band] ** 2)))
    rms, low = np.array(rms), np.array(low)

    # energy relative to the track's own loud sections (90th percentile)
    energy = 0.5 * rms / (np.percentile(rms, 90) + 1e-9) \
        + 0.5 * low / (np.percentile(low, 90) + 1e-9)
    energy = np.minimum(energy, 1.5)

    windows = np.convolve(energy, np.ones(4) / 4, mode="valid")   # mean of 4 bars
    full = np.where(windows >= FULL)[0]
    if len(full) == 0:
        return None
    first_full = int(full[0])
    last_full_end = int(full[-1]) + 4

    intro_bars = 0 if first_full < 4 else _snap(first_full)
    outro_start = min(_snap(last_full_end), n_bars)
    outro_bars = n_bars - outro_start
    clear_outro = True
    if outro_bars < 8:                    # ends abruptly: assume the last 16 bars
        outro_start = max(0, n_bars - 16)
        outro_bars = n_bars - outro_start
        clear_outro = False

    return {"bar": bar, "n_bars": n_bars, "first_beat": first_beat, "duration": duration,
            "intro_bars": intro_bars, "outro_start_bar": outro_start,
            "outro_bars": outro_bars, "clear_outro": clear_outro}


def analyze_file(path, bpm, first_beat=0.0):
    """Load an audio file and analyse it. Returns None on any failure (with the reason printed)."""
    import os
    if not path:
        print("   ! no file location for this track. Re-export your XML and make sure "
              "rb_compat.py is the latest version.")
        return None
    if not os.path.exists(path):
        print(f"   ! file not found: {path}\n"
              "     (moved/renamed, an unplugged drive, or macOS blocking access to the folder?\n"
              "      Run  python3 src/audiofiles.py  to check your Music folder, or use --music-folder)")
        return None
    if path.lower().endswith(".m4p"):
        print(f"   ! {path} is a protected Apple Music file (DRM): it cannot be analysed")
        return None
    try:
        import librosa
    except ImportError:
        print("   ! librosa is not installed: run  python3 -m pip install librosa")
        return None
    try:
        y, sr = librosa.load(path, sr=SR, mono=True)
    except Exception as exc:
        print(f"   ! could not decode {path}: {type(exc).__name__}: {exc}\n"
              "     (for mp3/m4a files try:  brew install ffmpeg)")
        return None
    info = analyze_samples(y, sr, bpm, first_beat)
    if info is None:
        print(f"   ! audio loaded but could not be analysed (BPM {bpm}, too short or no clear energy)")
    return info


def bar_time(info, bar_index):
    return info["first_beat"] + bar_index * info["bar"]


def plan_transition(a, b):
    """Where to start B while A plays, and where A leaves (times on A's own timeline)."""
    b_intro = b["intro_bars"] if b["intro_bars"] >= 8 else 8
    overlap = min(a["outro_bars"], b_intro, MAX_OVERLAP)
    overlap = max(8, (overlap // 8) * 8)
    overlap = min(overlap, a["outro_bars"])
    in_bar = a["outro_start_bar"]
    leave_bar = in_bar + overlap
    return {"overlap": overlap, "in_bar": in_bar, "leave_bar": leave_bar,
            "in_time": bar_time(a, in_bar), "leave_time": bar_time(a, leave_bar),
            "b_drop_time": bar_time(b, b["intro_bars"])}


def fmt(seconds):
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"
