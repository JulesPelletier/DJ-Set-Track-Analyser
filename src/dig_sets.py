#!/usr/bin/env python3
"""
dig_sets.py - find DJ sets on SoundCloud and work out their tracklists.

For each artist you give it, the script lists their uploads, keeps the long ones
(the DJ sets) and builds a tracklist in two ways:
  1. from the set's description, if the DJ posted a tracklist (free, instant)
  2. by fingerprinting the audio with Shazam (--identify), for sets without one

Requirements
  - Python 3.10+
  - ffmpeg on your PATH        (macOS: brew install ffmpeg | Windows: winget install ffmpeg)
  - pip install yt-dlp shazamio

Usage
  python3 src/dig_sets.py artists.txt                     # tracklists from descriptions only
  python3 src/dig_sets.py artists.txt --identify          # + fingerprint sets with no posted tracklist
  python3 src/dig_sets.py --set https://soundcloud.com/artist/some-set --identify   # test one set

artists.txt: one SoundCloud profile URL or username per line (lines starting with # are ignored).
It is looked for where you point to, then in the Scraping/ folder of the project, so you can keep it
there: Scraping/artists.txt.

Output (in the Scraping/ folder of the project by default, whatever folder you run it from)
  sets.json   - every set found, with metadata and its tracklist
  tracks.csv  - one row per track, ready to open in a spreadsheet

Re-running is safe: sets already processed are skipped (use --refresh to redo them).
Audio is only downloaded for --identify and deleted afterwards (unless --keep-audio).
Keep the audio for your own analysis only: don't share it.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import paths
from jobs import Cancelled

# --------------------------------------------------------------------------- helpers

# The app runs this script in a background thread: it sets its own logger and a stop check here.
_log = print
_check_stop = lambda: None            # noqa: E731  (raises to stop the run)


def log(*parts):
    _log(" ".join(str(p) for p in parts))


_progress = lambda done, total, current="": None   # noqa: E731


def configure_run(log_fn=None, stop_check=None, progress_fn=None):
    """Used by the app: send the messages to log_fn, call stop_check() between steps (it raises to
    stop) and progress_fn(done, total, current) after each set."""
    global _log, _check_stop, _progress
    _log = log_fn or print
    _check_stop = stop_check or (lambda: None)
    _progress = progress_fn or (lambda done, total, current="": None)


def fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def profile_url(entry: str) -> str:
    entry = entry.strip().rstrip("/")
    if entry.startswith("http"):
        return entry
    return f"https://soundcloud.com/{entry.lstrip('@')}"


def read_artists(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def get_ytdlp():
    try:
        import yt_dlp
    except ImportError:
        sys.exit("yt-dlp is missing. Install it with:  pip install yt-dlp")
    return yt_dlp


# --------------------------------------------------------------------------- SoundCloud


def set_record(info: dict, source_artist: str) -> dict:
    dur = info.get("duration") or 0
    return {
        "url": info.get("webpage_url") or info.get("url"),
        "id": info.get("id"),
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "source_artist": source_artist,
        "upload_date": info.get("upload_date"),
        "duration_s": int(dur),
        "duration": fmt_time(dur),
        "genre": info.get("genre"),
        "description": info.get("description") or "",
        "tracklist": [],
        "tracklist_source": None,
    }


def list_sets(artist: str, min_minutes: int, max_sets: int, scan_limit: int) -> list[dict]:
    """List an artist's uploads and keep the ones long enough to be DJ sets."""
    yt_dlp = get_ytdlp()
    url = profile_url(artist)
    if not url.endswith("/tracks"):
        url += "/tracks"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignoreerrors": True,
        "playlistend": scan_limit,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info is None:
        log(f"  ! could not read {url} (no internet, wrong artist name, or yt-dlp needs an update:"
            " pip install -U yt-dlp)")
    sets = []
    for e in (info or {}).get("entries") or []:
        if not e or (e.get("duration") or 0) < min_minutes * 60:
            continue
        sets.append(set_record(e, artist))
        if len(sets) >= max_sets:
            break
    return sets


def fetch_single(url: str) -> dict:
    yt_dlp = get_ytdlp()
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    return set_record(info, info.get("uploader") or "")


def download_audio(url: str, audio_dir: Path) -> Path:
    yt_dlp = get_ytdlp()
    audio_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio/best",
        "outtmpl": str(audio_dir / "%(id)s.%(ext)s"),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return Path(ydl.prepare_filename(info))


# --------------------------------------------------------------------------- tracklist from description

TS_RE = re.compile(r"^[\[(]?(\d{1,2}:\d{2}(?::\d{2})?)[\])]?\s*[-–—|.:]?\s*")
NUM_RE = re.compile(r"^#?\d{1,3}\s*[.)]\s*")
SPLIT_RE = re.compile(r"\s+[-–—]\s+")
LABEL_RE = re.compile(r"\s*\[([^\]]+)\]\s*$")
SKIP_WORDS = {"tracklist", "track list", "tracklisting", "setlist"}


def parse_tracklist(description: str) -> list[dict]:
    """Pull 'Artist - Title' lines (with optional numbers/timestamps) out of a description."""
    tracks = []
    for raw in description.splitlines():
        line = raw.strip().lstrip("•*·>-–— ").strip()
        if not line or len(line) > 160 or "http" in line.lower() or "www." in line.lower():
            continue
        start = None
        for _ in range(2):  # handles "01. [00:00] ..." and "[00:00] 01. ..."
            m = TS_RE.match(line)
            if m:
                start, line = m.group(1), line[m.end():]
            m = NUM_RE.match(line)
            if m:
                line = line[m.end():]
        parts = SPLIT_RE.split(line)
        if len(parts) >= 3 and parts[0].strip().isdigit():  # "01 - Artist - Title"
            parts = parts[1:]
        if len(parts) < 2:
            continue
        artist, title = parts[0].strip(), " - ".join(parts[1:]).strip()
        if not artist or not title or len(artist) > 80 or artist.lower() in SKIP_WORDS:
            continue
        label = None
        m = LABEL_RE.search(title)
        if m:
            label, title = m.group(1).strip(), title[: m.start()].strip()
        tracks.append({"pos": len(tracks) + 1, "start": start, "artist": artist,
                       "title": title, "label": label, "confidence": "posted"})
    # A real tracklist has several lines; one or two matches are usually just text.
    return tracks if len(tracks) >= 3 else []


# --------------------------------------------------------------------------- fingerprinting


async def recognize(shazam, path: Path):
    fn = getattr(shazam, "recognize", None) or shazam.recognize_song
    for attempt in range(3):
        try:
            return await fn(str(path))
        except Exception as e:  # network hiccups / rate limits
            wait = 10 * (attempt + 1)
            log(f"      Shazam error ({e.__class__.__name__}), retrying in {wait}s")
            await asyncio.sleep(wait)
    return None


def merge_hits(hits: list[dict], step: int) -> list[dict]:
    """Turn per-clip detections into a tracklist; a track seen again within a couple of
    steps (e.g. one bad clip in the middle of it) is merged into the same entry."""
    entries: list[dict] = []
    for h in hits:
        match = None
        for e in entries[-3:]:
            if e["_key"] == h["key"] and h["t"] - e["_last"] <= 3 * step:
                match = e
                break
        if match:
            match["_last"] = h["t"]
            match["hits"] += 1
        else:
            entries.append({"_key": h["key"], "_first": h["t"], "_last": h["t"],
                            "artist": h["artist"], "title": h["title"], "hits": 1})
    entries.sort(key=lambda e: e["_first"])
    out = []
    for i, e in enumerate(entries, 1):
        out.append({"pos": i, "start": fmt_time(e["_first"]), "artist": e["artist"],
                    "title": e["title"], "label": None, "hits": e["hits"],
                    "confidence": "high" if e["hits"] >= 2 else "low"})
    return out


async def identify_set(rec: dict, args) -> list[dict]:
    try:
        from shazamio import Shazam
    except ImportError:
        sys.exit("shazamio is missing. Install it with:  pip install shazamio")

    log("    downloading audio ...")
    audio = download_audio(rec["url"], Path(args.out) / "audio")
    shazam = Shazam()
    hits = []
    duration = rec["duration_s"]
    positions = list(range(args.step // 2, max(duration - args.clip, 0), args.step))
    log(f"    fingerprinting {len(positions)} clips ({args.clip}s every {args.step}s) ...")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for n, t in enumerate(positions, 1):
                _check_stop()
                clip = Path(tmp) / f"clip_{t}.wav"
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-t", str(args.clip),
                     "-i", str(audio), "-ac", "1", "-ar", "44100", str(clip)],
                    check=True,
                )
                res = await recognize(shazam, clip)
                track = (res or {}).get("track")
                if track:
                    key = track.get("key") or f"{track.get('subtitle')}|{track.get('title')}".lower()
                    hits.append({"t": t, "key": key, "artist": track.get("subtitle"),
                                 "title": track.get("title")})
                    label = f"{track.get('subtitle')} - {track.get('title')}"
                else:
                    label = "(no match)"
                log(f"      [{n}/{len(positions)}] {fmt_time(t):>8}  {label}")
                clip.unlink(missing_ok=True)
                await asyncio.sleep(args.pause)
    finally:
        if not args.keep_audio:
            audio.unlink(missing_ok=True)
    return merge_hits(hits, args.step)


# --------------------------------------------------------------------------- output


def save(results: dict, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    (out / "sets.json").write_text(json.dumps(list(results.values()), indent=2, ensure_ascii=False),
                                   encoding="utf-8")
    with open(out / "tracks.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["set_uploader", "set_title", "set_url", "set_date", "source", "pos", "start",
                    "track_artist", "track_title", "label", "confidence"])
        for s in results.values():
            for t in s["tracklist"]:
                w.writerow([s["uploader"], s["title"], s["url"], s["upload_date"], s["tracklist_source"],
                            t["pos"], t["start"], t["artist"], t["title"], t["label"], t["confidence"]])


def print_tracklist(rec: dict):
    for t in rec["tracklist"]:
        flag = "" if t["confidence"] in ("posted", "high") else "  (?)"
        start = f"{t['start']:>8}  " if t["start"] else ""
        log(f"      {t['pos']:>2}. {start}{t['artist']} - {t['title']}{flag}")


# --------------------------------------------------------------------------- main


def main():
    p = argparse.ArgumentParser(description="Find DJ sets on SoundCloud and extract their tracklists.")
    p.add_argument("artists_file", nargs="?", help="text file with one SoundCloud profile URL/username per line")
    p.add_argument("--set", action="append", default=[], metavar="URL", help="process a single set URL (repeatable)")
    p.add_argument("--identify", action="store_true", help="fingerprint sets that have no posted tracklist")
    p.add_argument("--force-identify", action="store_true", help="fingerprint even when a tracklist is posted")
    p.add_argument("--min-minutes", type=int, default=40, help="minimum length to count as a set (default 40)")
    p.add_argument("--max-sets", type=int, default=5, help="max sets per artist (default 5)")
    p.add_argument("--scan", type=int, default=50, help="how many recent uploads to scan per artist (default 50)")
    p.add_argument("--step", type=int, default=45, help="seconds between fingerprint clips (default 45)")
    p.add_argument("--clip", type=int, default=12, help="length of each fingerprint clip in seconds (default 12)")
    p.add_argument("--pause", type=float, default=1.5, help="pause between Shazam calls in seconds (default 1.5)")
    p.add_argument("--out", default=paths.SCRAPING_DIR, help="output folder (default: the Scraping folder of the project)")
    p.add_argument("--keep-audio", action="store_true", help="keep downloaded audio in <out>/audio")
    p.add_argument("--refresh", action="store_true", help="re-process sets already in sets.json")
    args = p.parse_args()

    if not args.artists_file and not args.set:
        p.error("give an artists file or at least one --set URL")

    artists = []
    if args.artists_file:
        artists_path = Path(args.artists_file).expanduser()
        if not artists_path.is_file() and (Path(paths.SCRAPING_DIR) / args.artists_file).is_file():
            artists_path = Path(paths.SCRAPING_DIR) / args.artists_file
        if not artists_path.is_file():
            sys.exit(f"Artists file not found: {args.artists_file} (also looked in {paths.SCRAPING_DIR})")
        artists = read_artists(artists_path)
    run(artists, args.set, args)


def run(artists: list[str], set_urls: list[str], args):
    """Find the sets of these artists (and the single set URLs) and write sets.json / tracks.csv.
    args: identify, force_identify, min_minutes, max_sets, scan, step, clip, pause, out, keep_audio,
    refresh. Used by the command line and by the app."""
    if (args.identify or args.force_identify) and not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found on PATH - it's needed for --identify")

    out = Path(args.out).expanduser()
    results: dict = {}
    if (out / "sets.json").exists():
        results = {s["url"]: s for s in json.loads((out / "sets.json").read_text(encoding="utf-8"))}

    # 1. collect sets
    todo: list[dict] = []
    for url in set_urls:
        _check_stop()
        log(f"Reading {url}")
        try:
            todo.append(fetch_single(url))
        except Cancelled:
            raise
        except Exception as e:
            log(f"  could not read {url}: {e}")
    for artist in artists:
        _check_stop()
        log(f"Scanning {artist} ...")
        try:
            found = list_sets(artist, args.min_minutes, args.max_sets, args.scan)
        except Exception as e:
            log(f"  could not read {artist}: {e}")
            continue
        log(f"  {len(found)} set(s) of {args.min_minutes}+ min")
        todo.extend(found)

    # 2. tracklists
    for n, rec in enumerate(todo, 1):
        _check_stop()
        _progress(n - 1, len(todo), rec.get("title") or "")
        prev = results.get(rec["url"])
        if prev and prev["tracklist"] and not args.refresh:
            log(f"\n= {rec['title']} (already done, skipping)")
            continue
        log(f"\n> {rec['uploader']} - {rec['title']} [{rec['duration']}]")
        rec["tracklist"] = parse_tracklist(rec["description"])
        if rec["tracklist"]:
            rec["tracklist_source"] = "description"
            log(f"    tracklist found in description ({len(rec['tracklist'])} tracks)")
        if args.force_identify or (args.identify and not rec["tracklist"]):
            try:
                rec["tracklist"] = asyncio.run(identify_set(rec, args))
                rec["tracklist_source"] = "shazam"
            except Cancelled:
                raise
            except Exception as e:
                log(f"    fingerprinting failed: {e}")
        if not rec["tracklist"]:
            log("    no tracklist" + ("" if args.identify else " (run with --identify to fingerprint it)"))
        print_tracklist(rec)
        results[rec["url"]] = rec
        save(results, out)  # save after every set so nothing is lost
        _progress(n, len(todo), rec.get("title") or "")

    log(f"\nDone. {len(results)} set(s) in {out / 'sets.json'} and {out / 'tracks.csv'}")
    return {"sets": len(results), "folder": str(out)}


if __name__ == "__main__":
    main()
