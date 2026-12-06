#!/usr/bin/env python3
"""
Set_app.py - Build a DJ set interactively in your browser, one track at a time.

  python3 Set_app.py                       (uses Database.xml in this folder)
  python3 Set_app.py path/to/Database.xml
  python3 Set_app.py --port 9000 --no-browser

The app opens on a landing page with three tools:
  Build a set        suggestions for the next track, mix points, export
  Extract acapellas  vocals of the tracks in your library or Music folder (needs ffmpeg + audio-separator)
  Dig sets           DJ sets and their tracklists from SoundCloud (needs yt-dlp, shazamio for --identify)

Project layout (this file is the only script in the project folder):
  Set_app.py     this file: starts the app
  src/           all the other scripts (ui_assets.py holds the pages of the tools)
  Pairing/       written by the "Initialize" button: pairs.csv, analysis.json, audio_files.csv
  Classification/  written by src/vibes.py: vibes.csv and one folder per vibe
  Sets/          the sets you export from the app
  Acapellas/     extracted vocals (Instrumentals/ if you ask for them)
  Scraping/      sets and tracklists found by "Dig sets" (sets.json, tracks.csv, artists.txt)

Needs numpy.
Audio analysis (optional checkbox in the page) also needs: python3 -m pip install librosa

How it works:
  0. (Optional) "Initialize" reads your XML, checks every audio file and stores the pairing of
     each track in the Pairing folder. Run it again after you export a new XML.
  1. Search and pick your starting track, and enter how many minutes you will play.
  2. The app suggests 5 tracks that mix well with the last one. Click the one you want.
  3. Repeat until the set covers your time. Export it as a text report and a Rekordbox playlist.

Every track has a "Preview" button: it plays the track and shows its waveform (colours show the
bass, mids and highs, like Rekordbox). Click or drag on the waveform to jump around. The preview
plays the audio files listed in your Rekordbox export, straight from your computer.

Everything runs on your own computer (127.0.0.1); nothing is uploaded anywhere.
"""
import argparse
import contextlib
import datetime
import io
import json
import mimetypes
import os
import re
import sys
import webbrowser
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import threading

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "src"))        # the other scripts live in src/

import audiofiles                                    # noqa: E402
import paths                                         # noqa: E402
import pipeline                                      # noqa: E402
import tools_api                                     # noqa: E402
import ui_assets                                     # noqa: E402
import transitions                                   # noqa: E402
from rb_compat import Scorer, label, load_library, resolve_xml    # noqa: E402
from set_builder import (DEFAULT_PLAY_FRACTION, DEFAULT_SECONDS, Context, next_scores,
                         plan_set, write_playlist_xml)

SETS_DIR = paths.SETS_DIR
SUGGESTIONS = 5
AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".mp4": "audio/mp4",
               ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg", ".oga": "audio/ogg",
               ".opus": "audio/ogg", ".aif": "audio/aiff", ".aiff": "audio/aiff"}


class App:
    def __init__(self, xml_path):
        self.xml = xml_path
        self.tracks = load_library(xml_path)
        if not self.tracks:
            sys.exit("No tracks found. Is this a Rekordbox XML export?")
        self.scorer = Scorer(self.tracks)
        self.ctx = Context(self.tracks)
        self.tools = tools_api.Tools(self)
        self.init_lock = threading.Lock()
        self.init = {"state": "idle", "step": "", "done": 0, "total": 0, "error": None}
        self.infos = {}      # audio analysis cache: track index -> info or None
        self.errors = {}     # track index -> why the analysis failed

    # --- helpers -----------------------------------------------------------
    def track_json(self, i):
        t = self.tracks[i]
        c = t["camelot"]
        return {"i": i, "name": t["name"], "artist": t["artist"],
                "key": f"{c[0]}{c[1]}" if c else (t["tonality"] or "?"),
                "bpm": round(t["bpm"], 1), "genre": t["genre"],
                "seconds": t.get("seconds") or 0}

    def key_relation(self, a, b):
        k1, k2 = self.tracks[a]["camelot"], self.tracks[b]["camelot"]
        if not k1 or not k2:
            return "key unknown"
        d = abs(k1[0] - k2[0])
        d = min(d, 12 - d)
        if k1[1] == k2[1]:
            return {0: "same key", 1: "adjacent key", 2: "energy move"}.get(d, "other")
        return "relative major/minor" if d == 0 else "other"

    def analyse(self, path):
        for i in path:
            if i in self.infos:
                continue
            t = self.tracks[i]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                info = transitions.analyze_file(
                    audiofiles.audio_path(t), t["bpm"], t.get("first_beat", 0.0))
            self.infos[i] = info
            if info is None:
                lines = [ln.strip().lstrip("!").strip() for ln in buf.getvalue().splitlines()
                         if ln.strip()]
                self.errors[i] = " ".join(lines) or "analysis failed"

    def timeline(self, path, frac, use_audio):
        """(plans, total_seconds, warnings). plans[k] covers the move from path[k] to path[k+1]."""
        if use_audio:
            self.analyse(path)
            plans, total = plan_set(path, self.tracks, self.infos, frac)
            warnings = [f"{label(self.tracks[i])}: {self.errors.get(i, 'analysis failed')}"
                        for i in path if self.infos.get(i) is None]
            for k, p in enumerate(plans):
                if p:
                    p["clear_outro"] = bool(self.infos[path[k]]["clear_outro"])
            return plans, total, warnings
        total = sum((self.tracks[i].get("seconds") or DEFAULT_SECONDS) * frac for i in path)
        return None, total, []

    def pick_diverse(self, row, count):
        """Top candidates, nudged so the 5 options are not all the same key."""
        order = [int(j) for j in np.argsort(-row)[:80] if np.isfinite(row[j])]
        picks = []
        codes = self.ctx.key_code
        while order and len(picks) < count:
            best, best_v = None, -1e9
            for j in order:
                clash = sum(1 for p in picks if codes[j] >= 0 and codes[p] == codes[j])
                v = row[j] - 0.04 * clash
                if v > best_v:
                    best, best_v = j, v
            picks.append(best)
            order.remove(best)
        return picks

    @staticmethod
    def read_settings(p):
        path = [int(x) for x in p.get("path", [])]
        if not path:
            raise ValueError("The set is empty.")
        return (path,
                min(600.0, max(1.0, float(p.get("minutes", 60)))),
                min(1.0, max(0.3, float(p.get("frac", DEFAULT_PLAY_FRACTION)))),
                bool(p.get("use_audio")))

    def check_path(self, path):
        n = len(self.tracks)
        if any(i < 0 or i >= n for i in path) or len(set(path)) != len(path):
            raise ValueError("Invalid track list.")

    # --- API ---------------------------------------------------------------
    def suggest(self, p):
        path, minutes, frac, use_audio = self.read_settings(p)
        self.check_path(path)
        target = minutes * 60
        plans, total, warnings = self.timeline(path, frac, use_audio)
        done = total >= target
        resp = {"total": total, "target": target, "done": done, "audio": use_audio,
                "plans": plans, "warnings": warnings, "suggestions": [], "message": ""}
        if done:
            return resp

        start_bpm = self.tracks[path[0]]["bpm"] or 120.0
        try:
            end_bpm = float(p.get("end_bpm") or start_bpm)
        except (TypeError, ValueError):
            end_bpm = start_bpm
        target_bpm = start_bpm + (end_bpm - start_bpm) * min(1.0, total / target)

        shuffle = int(p.get("shuffle") or 0)
        rng = np.random.default_rng(shuffle * 7919 + path[-1]) if shuffle else None
        base = self.scorer.row(path[-1])
        row = next_scores(self.ctx, base, path, target_bpm, rng, 0.25 if shuffle else 0.0)
        prev_bpm = self.tracks[path[-1]]["bpm"]
        for j in self.pick_diverse(row, SUGGESTIONS):
            s = self.track_json(j)
            s["score"] = round(float(base[j]), 2)
            s["relation"] = self.key_relation(path[-1], j)
            s["bpm_diff"] = round(self.tracks[j]["bpm"] - prev_bpm, 1) if prev_bpm else None
            resp["suggestions"].append(s)
        if not resp["suggestions"]:
            resp["message"] = ("No compatible tracks left after this one. "
                               "Undo the last track, or add more tracks to your library.")
        return resp

    def report(self, path, plans, total, minutes, frac, use_audio):
        how = ("measured from the audio" if use_audio
               else f"estimated, playing {frac:.0%} of each track")
        lines = [f"Set from {self.tracks[path[0]]['name']}: {len(path)} tracks, "
                 f"{total / 60:.0f} min ({how}), target {minutes:.0f} min", ""]
        for pos, i in enumerate(path):
            lines.append(f"{pos + 1:>2}. {label(self.tracks[i])}")
            if plans and pos < len(plans):
                p = plans[pos]
                if p:
                    note = "" if p.get("clear_outro", True) else " (no clear outro, using the last 16 bars)"
                    lines.append(
                        f"      -> start next track at {transitions.fmt(p['in_time'])} "
                        f"(bar {p['in_bar'] + 1}), leave this one at "
                        f"{transitions.fmt(p['leave_time'])} (bar {p['leave_bar'] + 1}), "
                        f"{p['overlap']}-bar overlap; set clock {transitions.fmt(p['clock'])}{note}")
                else:
                    lines.append("      -> no audio analysis for this transition")
        return "\n".join(lines) + "\n"

    # --- "Initialize": XML analysis + pairing, run in the background -----------------------
    def init_status(self):
        with self.init_lock:
            st = dict(self.init)
        st["summary"] = pipeline.read_summary()
        return st

    def start_init(self):
        with self.init_lock:
            if self.init["state"] == "running":
                return self.init_status()
            self.init = {"state": "running", "step": "Reading the library", "done": 0,
                         "total": 0, "error": None}
        threading.Thread(target=self._run_init, daemon=True).start()
        return self.init_status()

    def _run_init(self):
        def progress(step, done, total):
            with self.init_lock:
                self.init.update(step=step, done=done, total=total)
        try:
            pipeline.initialize(self.xml, self.tracks, self.scorer, progress=progress)
            state, error = "done", None
        except Exception as exc:                 # shown in the page; the app keeps running
            state, error = "error", f"{type(exc).__name__}: {exc}"
        with self.init_lock:
            self.init.update(state=state, error=error)

    def export(self, p):
        path, minutes, frac, use_audio = self.read_settings(p)
        self.check_path(path)
        plans, total, _ = self.timeline(path, frac, use_audio)
        text = self.report(path, plans, total, minutes, frac, use_audio)
        os.makedirs(SETS_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", self.tracks[path[0]]["name"]).strip("-")[:30] or "set"
        base = f"set_{stamp}_{slug}"
        with open(os.path.join(SETS_DIR, base + ".txt"), "w", encoding="utf-8") as f:
            f.write(text)
        write_playlist_xml(self.xml, os.path.join(SETS_DIR, base + ".xml"),
                           [(f"Set from {self.tracks[path[0]]['name']}",
                             [self.tracks[i]["id"] for i in path])])
        return {"txt": base + ".txt", "xml": base + ".xml", "folder": SETS_DIR, "report": text}


def render_page():
    """The page, with the landing page and the tool views (src/ui_assets.py) put in place."""
    return PAGE.replace("<!--TOOLS_VIEWS-->", ui_assets.HTML)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):   # keep the terminal quiet
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def serve_ui(self, name):
            """The style and script of the tool pages (src/ui_assets.py)."""
            files = {"tools.css": (ui_assets.CSS, "text/css; charset=utf-8"),
                     "tools.js": (ui_assets.JS, "text/javascript; charset=utf-8")}
            if name not in files:
                return self.send(404, json.dumps({"error": "not found"}))
            self.send(200, files[name][0], files[name][1])

        def serve_audio(self, raw):
            """Stream a track's audio file, with Range support so the player can seek."""
            try:
                idx = int(raw.split("?")[0])
                path = audiofiles.audio_path(app.tracks[idx])
            except (ValueError, IndexError):
                return self.send(404, json.dumps({"error": "unknown track"}))
            if not path or not os.path.isfile(path):
                if path and audiofiles.folder_state(os.path.dirname(path)) == "denied":
                    msg = f"Cannot read {path}. {audiofiles.PERMISSION_HELP}"
                else:
                    msg = (f"Audio file not found: {path or 'no file location in the XML'}. "
                           "Run python3 src/audiofiles.py to check your Music folder.")
                print(f"[audio] {label(app.tracks[idx])}: {msg}")
                return self.send(404, json.dumps({"error": msg}))
            if audiofiles.is_protected(path):
                print(f"[audio] {label(app.tracks[idx])}: protected Apple Music file")
                return self.send(415, json.dumps({"error": (
                    "This is a protected Apple Music file (DRM): it cannot be played here.")}))
            try:
                open(path, "rb").close()
            except OSError as exc:
                msg = f"The file exists but cannot be read ({exc.strerror}): {path}. {audiofiles.PERMISSION_HELP}"
                print(f"[audio] {label(app.tracks[idx])}: {msg}")
                return self.send(403, json.dumps({"error": msg}))
            size = os.path.getsize(path)
            ctype = (AUDIO_TYPES.get(os.path.splitext(path)[1].lower())
                     or mimetypes.guess_type(path)[0] or "application/octet-stream")
            start, end, status = 0, size - 1, 200
            m = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                else:                                   # "last N bytes"
                    start = max(0, size - int(m.group(2)))
                if size == 0 or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                status = 206
            if start == 0:
                print(f"[audio] {label(app.tracks[idx])}: sending {size / 1e6:.1f} MB from {path}")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(max(0, end - start + 1)))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "private, max-age=600")
            self.end_headers()
            try:
                with open(path, "rb") as fh:
                    fh.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = fh.read(min(65536, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass                                    # the browser stopped reading: normal

        def do_GET(self):
            if self.path.startswith("/audio/"):
                return self.serve_audio(self.path[len("/audio/"):])
            if self.path in ("/", "/index.html"):
                return self.send(200, render_page(), "text/html; charset=utf-8")
            if self.path.startswith("/ui/"):
                return self.serve_ui(self.path[len("/ui/"):].split("?")[0])
            route, _, qs = self.path.partition("?")
            if route.startswith("/api/") and route != "/api/tracks" and route != "/api/init":
                try:
                    found = app.tools.get(route, {k: v[0] for k, v in parse_qs(qs).items()})
                except Exception as exc:
                    return self.send(400, json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
                if found is not None:
                    return self.send(200, json.dumps(found))
            if self.path == "/api/init":
                return self.send(200, json.dumps(app.init_status()))
            if self.path == "/api/tracks":
                return self.send(200, json.dumps([app.track_json(i) for i in range(len(app.tracks))]))
            if self.path.startswith("/sets/"):
                name = os.path.basename(self.path[len("/sets/"):])
                full = os.path.join(SETS_DIR, name)
                if name and os.path.isfile(full):
                    with open(full, "rb") as f:
                        data = f.read()
                    ctype = "application/xml" if name.endswith(".xml") else "text/plain; charset=utf-8"
                    return self.send(200, data, ctype,
                                     {"Content-Disposition": f'attachment; filename="{name}"'})
            self.send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/suggest":
                    return self.send(200, json.dumps(app.suggest(payload)))
                if self.path == "/api/init":
                    return self.send(200, json.dumps(app.start_init()))
                if self.path == "/api/export":
                    return self.send(200, json.dumps(app.export(payload)))
                found = app.tools.post(self.path, payload)
                if found is not None:
                    return self.send(200, json.dumps(found))
                self.send(404, json.dumps({"error": "not found"}))
            except Exception as exc:        # show the problem in the page instead of crashing
                self.send(400, json.dumps({"error": f"{type(exc).__name__}: {exc}"}))

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--music-folder", action="append",
                    help="folder with your music, used when a file is not where the XML says "
                         "(can be repeated)")
    args = ap.parse_args()
    if args.music_folder:
        audiofiles.configure(args.music_folder)

    app = App(resolve_xml(args.xml))
    print(f"Loaded {len(app.tracks)} tracks from {app.xml}")
    print(f"Project folder: {paths.ROOT}")
    print(audiofiles.describe_folders())

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
            break
        except OSError:
            continue
    if server is None:
        sys.exit("Could not open a local port. Try --port 9000.")
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Open {url}   (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye")


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DJ Toolkit</title>
<link rel="stylesheet" href="/ui/tools.css">
<style>
  :root {
    --bg:#0f1115; --panel:#181b22; --panel2:#20242e; --line:#2c313d; --text:#e9ebf1;
    --muted:#98a0b0; --accent:#8b6cff; --accent2:#2dd4a7; --warn:#f5a524; --danger:#ff6370;
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font:15px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  header { padding:18px 24px; border-bottom:1px solid var(--line); display:flex;
           align-items:baseline; gap:14px; }
  header h1 { margin:0; font-size:20px; }
  header span { color:var(--muted); font-size:13px; }
  main { max-width:1100px; margin:0 auto; padding:24px; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:20px; }
  label { display:block; font-size:13px; color:var(--muted); margin:0 0 6px; }
  input[type=text], input[type=number] {
    width:100%; background:var(--panel2); color:var(--text); border:1px solid var(--line);
    border-radius:10px; padding:11px 12px; font-size:15px; outline:none; }
  input:focus { border-color:var(--accent); }
  button { font:inherit; color:var(--text); background:var(--panel2); border:1px solid var(--line);
           border-radius:10px; padding:10px 14px; cursor:pointer; }
  button:hover:not(:disabled) { border-color:var(--accent); }
  button:disabled { opacity:.45; cursor:not-allowed; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; font-weight:600; }
  .row { display:flex; gap:14px; flex-wrap:wrap; }
  .row > div { flex:1 1 200px; }
  .stack > * + * { margin-top:16px; }
  details summary { cursor:pointer; color:var(--muted); font-size:13px; }
  .combo { position:relative; }
  .list { position:absolute; left:0; right:0; top:100%; margin-top:6px; z-index:10; max-height:360px;
          overflow:auto; background:var(--panel2); border:1px solid var(--line); border-radius:10px; }
  .opt { padding:9px 12px; cursor:pointer; border-bottom:1px solid var(--line); }
  .opt:last-child { border-bottom:0; }
  .opt.hi, .opt:hover { background:#2a2f3d; }
  .opt .t { font-weight:600; }
  .opt .a { color:var(--muted); font-size:13px; }
  .empty { padding:12px; color:var(--muted); }
  .chip { display:inline-block; padding:1px 8px; border-radius:99px; font-size:12px;
          background:#262b37; color:var(--muted); margin:3px 6px 0 0; white-space:nowrap; }
  .chip.key { color:#c9baff; background:#2a2547; }
  .chip.good { color:#8ff0d3; background:#143a31; }
  .hidden { display:none !important; }
  .top { display:flex; gap:20px; align-items:center; flex-wrap:wrap; margin-bottom:18px; }
  .progress { flex:1 1 320px; }
  .bar { height:10px; border-radius:99px; background:var(--panel2); overflow:hidden; }
  .bar > div { height:100%; background:var(--accent); transition:width .3s; }
  .bar.done > div { background:var(--accent2); }
  .ptext { display:flex; justify-content:space-between; font-size:13px; color:var(--muted); margin-top:6px; }
  .mins { width:110px; }
  .cols { display:grid; grid-template-columns: 1fr 1.15fr; gap:20px; }
  @media (max-width: 860px) { .cols { grid-template-columns:1fr; } }
  h2 { font-size:14px; letter-spacing:.04em; text-transform:uppercase; color:var(--muted);
       margin:0 0 12px; font-weight:600; }
  ol.set { list-style:none; margin:0; padding:0; }
  ol.set li { padding:10px 0; border-bottom:1px solid var(--line); display:flex; gap:12px; }
  ol.set li:last-child { border-bottom:0; }
  .num { color:var(--muted); width:22px; text-align:right; flex:none; }
  .ttl { font-weight:600; }
  .sub { color:var(--muted); font-size:13px; }
  .trans { margin-top:6px; font-size:13px; color:#b7e8d9; }
  .trans.bad { color:var(--warn); }
  .opts { display:grid; gap:10px; }
  .cardwrap { background:var(--panel2); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
  .cardwrap:has(.opt-card:hover:not(:disabled)) { border-color:var(--accent); }
  .opts button.opt-card { display:block; background:transparent; border:0; border-radius:0;
                          text-align:left; padding:12px 14px 6px; width:100%; }
  .opts button.opt-card .ttl { font-size:15px; }
  .cardwrap .pvrow { padding:0 14px 12px; margin-top:0; }
  .pvrow { margin-top:8px; }
  .pv-btn { padding:3px 11px; font-size:12px; border-radius:99px; }
  .pv-btn.active { border-color:var(--accent); color:#c9baff; }
  .pv-btn { display:inline-flex; align-items:center; justify-content:center; gap:6px; }
  .pv-btn svg { flex:none; }
  .pv { margin-top:8px; background:#12141a; border:1px solid var(--line); border-radius:10px;
        padding:8px 10px 10px; }
  .pv-top { display:flex; align-items:center; gap:10px; margin-bottom:6px; font-size:12px; color:var(--muted); }
  .pv-top .pv-play { width:32px; padding:3px 0; }
  .pv-time { font-variant-numeric:tabular-nums; white-space:nowrap; }
  .pv-status { flex:1; min-width:0; font-size:12px; line-height:1.3; white-space:normal; overflow-wrap:anywhere; }
  .pv-status.bad { color:var(--warn); }
  .pv-canvas { display:block; width:100%; height:64px; cursor:pointer; border-radius:6px;
               background:#0c0e12; touch-action:none; }
  .scorepill { float:right; font-size:12px; color:var(--accent2); }
  .actions { display:flex; gap:10px; flex-wrap:wrap; margin-top:16px; }
  .banner { background:#123329; border:1px solid #1f5a49; color:#aef2dc; border-radius:12px;
            padding:14px 16px; }
  .warn { background:#33270f; border:1px solid #5d4515; color:#ffd48a; border-radius:12px;
          padding:10px 14px; font-size:13px; margin-top:14px; }
  .err { background:#3a1519; border:1px solid #6a2a31; color:#ffb3ba; border-radius:12px;
         padding:10px 14px; margin-bottom:14px; }
  pre { background:var(--panel2); border:1px solid var(--line); border-radius:10px; padding:12px;
        overflow:auto; font-size:12px; white-space:pre-wrap; }
  a { color:#b8a7ff; }
  .spin { color:var(--muted); padding:8px 0; }
  .init { display:flex; align-items:center; gap:16px; margin-bottom:18px; }
  .init .txt { flex:1; min-width:0; }
  .init .info { color:var(--muted); font-size:13px; margin-top:2px; }
  .init .info.bad { color:var(--danger); }
  .init .info.stale { color:var(--warn); }
  .init .meter { height:6px; background:var(--panel2); border-radius:3px; margin-top:8px; overflow:hidden; }
  .init .meter div { height:100%; background:var(--accent2); width:0%; transition:width .2s; }
</style>
</head>
<body>
<header><button id="homeBtn" class="hidden">&larr; Home</button><h1>DJ Toolkit</h1><span id="count"></span></header>
<main>
  <div id="err" class="err hidden"></div>

  <!--TOOLS_VIEWS-->

  <div id="view-build" class="view hidden">
  <section id="init" class="card init">
    <div class="txt">
      <strong>Library analysis and pairing</strong>
      <div id="initInfo" class="info">Checking...</div>
      <div id="initMeter" class="meter hidden"><div></div></div>
    </div>
    <button id="initBtn" class="primary" disabled>Initialize</button>
  </section>

  <section id="setup" class="card stack">
    <div>
      <label for="q">Starting track (type a title or an artist)</label>
      <div class="combo">
        <input id="q" type="text" placeholder="Start typing..." autocomplete="off">
        <div id="list" class="list hidden"></div>
      </div>
    </div>
    <div class="row">
      <div><label for="minutes">How long will you play? (minutes)</label>
        <input id="minutes" type="number" min="1" max="600" value="60"></div>
    </div>
    <details>
      <summary>Advanced</summary>
      <div class="row" style="margin-top:12px">
        <div><label for="frac">Share of each track you actually play (%)</label>
          <input id="frac" type="number" min="30" max="100" value="65"></div>
        <div><label for="endbpm">Finish around this BPM (optional)</label>
          <input id="endbpm" type="number" min="60" max="200" placeholder="same as the first track"></div>
      </div>
      <label style="margin-top:14px"><input id="audio" type="checkbox">
        Analyse the audio for real transition times and set length (slower, needs librosa)</label>
    </details>
    <div><button id="start" class="primary" disabled>Start the set</button></div>
  </section>

  <section id="build" class="hidden">
    <div class="card top">
      <div class="progress">
        <div class="bar" id="bar"><div style="width:0%"></div></div>
        <div class="ptext"><span id="ptime"></span><span id="pmode"></span></div>
      </div>
      <div><label for="minutes2">Set length (min)</label>
        <input id="minutes2" class="mins" type="number" min="1" max="600"></div>
    </div>
    <div id="warns"></div>
    <div class="cols">
      <div class="card"><h2>Your set</h2><ol id="setlist" class="set"></ol></div>
      <div class="card">
        <h2 id="pickTitle">Pick the next track</h2>
        <div id="spin" class="spin hidden"></div>
        <div id="opts" class="opts"></div>
        <div id="doneBox"></div>
        <div class="actions">
          <button id="shuffle">Show other options</button>
          <button id="undo">Undo last track</button>
          <button id="export">Export set</button>
          <button id="restart">Start over</button>
        </div>
        <div id="exported"></div>
      </div>
    </div>
  </section>
  </div>
</main>

<script>
const $ = s => document.querySelector(s);
function el(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) { if (k == null) continue; e.append(k.nodeType ? k : document.createTextNode(k)); }
  return e;
}
const fmt = s => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const chip = (text, cls) => el('span', { class: 'chip' + (cls ? ' ' + cls : '') }, text);

let tracks = [], path = [], shuffle = 0, last = null, busy = false, chosen = null;
let matches = [], hi = -1;

function showError(msg) { const e = $('#err'); e.textContent = msg || ''; e.classList.toggle('hidden', !msg); }

async function api(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                               body: JSON.stringify(body) });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || 'Request failed');
  return data;
}

// ---- starting track search ------------------------------------------------
function search(text) {
  const toks = text.toLowerCase().split(/\s+/).filter(Boolean);
  let out = tracks;
  if (toks.length) {
    out = tracks.filter(t => toks.every(w => t.hay.includes(w)));
    out.sort((a, b) => (b.hay.startsWith(toks[0]) - a.hay.startsWith(toks[0])));
  }
  return out.slice(0, 12);
}
function renderList() {
  const box = $('#list');
  box.replaceChildren();
  if (!matches.length) box.append(el('div', { class: 'empty' }, 'No track found in your library'));
  matches.forEach((t, n) => {
    const row = el('div', { class: 'opt' + (n === hi ? ' hi' : '') },
      el('div', { class: 't' }, t.name),
      el('div', { class: 'a' }, t.artist || 'Unknown artist'),
      chip(t.key, 'key'), chip(t.bpm + ' BPM'));
    row.addEventListener('mousedown', ev => { ev.preventDefault(); choose(t); });
    box.append(row);
  });
  box.classList.remove('hidden');
}
function choose(t) {
  chosen = t;
  $('#q').value = (t.artist ? t.artist + ' - ' : '') + t.name;
  $('#list').classList.add('hidden');
  $('#start').disabled = false;
}
$('#q').addEventListener('input', () => {
  chosen = null; $('#start').disabled = true;
  matches = search($('#q').value); hi = matches.length ? 0 : -1; renderList();
});
$('#q').addEventListener('focus', () => {
  if (!chosen) { matches = search($('#q').value); hi = matches.length ? 0 : -1; renderList(); }
});
$('#q').addEventListener('blur', () => $('#list').classList.add('hidden'));
$('#q').addEventListener('keydown', ev => {
  if (ev.key === 'ArrowDown') { hi = Math.min(matches.length - 1, hi + 1); renderList(); ev.preventDefault(); }
  else if (ev.key === 'ArrowUp') { hi = Math.max(0, hi - 1); renderList(); ev.preventDefault(); }
  else if (ev.key === 'Enter') { if (matches[hi]) choose(matches[hi]); ev.preventDefault(); }
  else if (ev.key === 'Escape') { $('#list').classList.add('hidden'); }
});

// ---- building the set -----------------------------------------------------
function settings() {
  return {
    path, shuffle,
    minutes: parseFloat($('#minutes2').value) || 60,
    frac: (parseFloat($('#frac').value) || 65) / 100,
    end_bpm: parseFloat($('#endbpm').value) || null,
    use_audio: $('#audio').checked,
  };
}
async function refresh() {
  if (busy) return;
  busy = true; showError('');
  const spin = $('#spin');
  spin.textContent = $('#audio').checked ? 'Analysing audio, this can take a few seconds per track...' : 'Finding matches...';
  spin.classList.remove('hidden');
  document.querySelectorAll('#build button:not(.pv-btn)').forEach(b => b.disabled = true);
  try { last = await api('/api/suggest', settings()); render(); }
  catch (e) { showError(e.message); }
  busy = false;
  spin.classList.add('hidden');
  document.querySelectorAll('#build button:not(.pv-btn)').forEach(b => b.disabled = false);
  $('#undo').disabled = path.length < 2;
  if (last && last.done) $('#shuffle').disabled = true;
}
function render() {
  const r = last, pct = Math.min(100, r.total / r.target * 100);
  $('#bar').classList.toggle('done', r.done);
  $('#bar > div').style.width = pct + '%';
  $('#ptime').textContent = fmt(r.total) + ' of ' + fmt(r.target);
  const est = 'estimated (' + Math.round(settings().frac * 100) + '% of each track played)';
  $('#pmode').textContent = !r.audio ? est
    : (r.warnings && r.warnings.length ? 'partly estimated: some tracks could not be analysed' : 'measured from the audio');

  const warns = $('#warns'); warns.replaceChildren();
  if (r.warnings && r.warnings.length)
    warns.append(el('div', { class: 'warn' },
      'Some tracks could not be analysed, so their timings are estimated:',
      ...r.warnings.map(w => el('div', {}, w))));

  const ol = $('#setlist'); ol.replaceChildren();
  path.forEach((idx, k) => {
    const t = tracks[idx];
    const body = el('div', {},
      el('div', { class: 'ttl' }, t.name), el('div', { class: 'sub' }, t.artist || 'Unknown artist'),
      chip(t.key, 'key'), chip(t.bpm + ' BPM'));
    body.append(pvRow(idx, markProps(r, k)));
    const p = r.plans && r.plans[k];
    if (r.plans && k < r.plans.length) {
      body.append(p
        ? el('div', { class: 'trans' }, 'Start the next track at ' + fmt(p.in_time) + ' (bar ' + (p.in_bar + 1) +
            '), leave this one at ' + fmt(p.leave_time) + ' (bar ' + (p.leave_bar + 1) + '), ' + p.overlap +
            '-bar overlap. Set clock ' + fmt(p.clock) + (p.clear_outro ? '' : '. No clear outro: using the last 16 bars.'))
        : el('div', { class: 'trans bad' }, 'No audio analysis for this transition'));
    }
    ol.append(el('li', {}, el('div', { class: 'num' }, String(k + 1)), body));
  });

  const opts = $('#opts'); opts.replaceChildren();
  $('#doneBox').replaceChildren();
  if (r.done) {
    $('#pickTitle').textContent = 'Set complete';
    $('#doneBox').append(el('div', { class: 'banner' },
      'Your set covers ' + fmt(r.total) + ' (target ' + fmt(r.target) + '). Export it below, or undo the last track to keep editing.'));
  } else {
    $('#pickTitle').textContent = 'Pick the next track';
    r.suggestions.forEach(s => {
      const diff = s.bpm_diff == null ? '' : ' (' + (s.bpm_diff > 0 ? '+' : '') + s.bpm_diff + ')';
      opts.append(el('div', { class: 'cardwrap' },
        el('button', { class: 'opt-card', onclick: () => pick(s.i) },
          el('span', { class: 'scorepill' }, 'match ' + s.score.toFixed(2)),
          el('div', { class: 'ttl' }, s.name),
          el('div', { class: 'sub' }, s.artist || 'Unknown artist'),
          chip(s.key, 'key'), chip(s.relation, s.relation === 'same key' || s.relation === 'adjacent key' ? 'good' : ''),
          chip(s.bpm + ' BPM' + diff), s.genre ? chip(s.genre) : null),
        pvRow(s.i)));
    });
    if (r.message) opts.append(el('div', { class: 'empty' }, r.message));
  }
  remountPreview();
}
function pick(i) { path.push(i); shuffle = 0; $('#exported').replaceChildren(); refresh(); }

$('#start').addEventListener('click', () => {
  if (!chosen) return;
  path = [chosen.i]; shuffle = 0;
  $('#minutes2').value = $('#minutes').value;
  $('#setup').classList.add('hidden'); $('#build').classList.remove('hidden');
  $('#exported').replaceChildren();
  refresh();
});
$('#shuffle').addEventListener('click', () => { shuffle += 1; refresh(); });
$('#undo').addEventListener('click', () => { if (path.length > 1) { path.pop(); shuffle = 0; $('#exported').replaceChildren(); refresh(); } });
$('#restart').addEventListener('click', () => {
  stopPreview();
  path = []; last = null; showError('');
  $('#build').classList.add('hidden'); $('#setup').classList.remove('hidden');
});
$('#minutes2').addEventListener('change', () => { if (path.length) refresh(); });
$('#export').addEventListener('click', async () => {
  const box = $('#exported'); box.replaceChildren();
  try {
    const r = await api('/api/export', settings());
    const pre = el('pre', {}, r.report);
    box.append(el('div', { class: 'banner', style: 'margin-top:16px' },
      'Saved in ', r.folder, '. ',
      el('a', { href: '/sets/' + r.txt }, 'Download the text report'), ' or ',
      el('a', { href: '/sets/' + r.xml }, 'the Rekordbox playlist (XML)'), '.'),
      el('div', { class: 'actions' }, el('button', { onclick: () => navigator.clipboard.writeText(r.report) }, 'Copy report')),
      pre);
  } catch (e) { showError(e.message); }
});

// ---- track preview: play button + coloured waveform (like Rekordbox) ------------------------
// The coloured waveform needs the browser to decode the whole file, which can be slow or fail on big
// files. It is OFF: the preview just plays the music, with a seek bar and your transition markers.
// Set this to true to get the waveform back.
const WAVEFORM = false;
const pv = { idx: null, audio: new Audio(), cache: new Map(), data: null, base: null, token: 0,
             marks: null, fileError: null, seeking: false, raf: 0, el: null };
pv.audio.preload = 'auto';
const ICONS = {
  play: '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 1l7 4-7 4z" fill="currentColor"/></svg>',
  pause: '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 1h2v8H2zM6 1h2v8H6z" fill="currentColor"/></svg>',
  close: '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 2l6 6M8 2l-6 6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
};
function setBtn(btn, icon, text) { btn.innerHTML = ICONS[icon] + (text ? '<span>' + text + '</span>' : ''); }   // constant strings only
const numOrNull = v => (v === undefined || v === null || v === '' || !isFinite(Number(v))) ? null : Number(v);
const marksOf = slot => ({ in: numOrNull(slot.dataset.in), leave: numOrNull(slot.dataset.leave),
                           drop: numOrNull(slot.dataset.drop) });

// where the transition markers go, when the audio has been analysed
function markProps(r, k) {
  const o = {}, p = r.plans && r.plans[k], prev = r.plans && k > 0 ? r.plans[k - 1] : null;
  if (p) { o['data-in'] = p.in_time; o['data-leave'] = p.leave_time; }
  if (prev && prev.b_drop_time != null) o['data-drop'] = prev.b_drop_time;
  return o;
}
function pvRow(i, marks) {
  const slot = el('div', Object.assign({ class: 'pv-slot', 'data-i': i }, marks || {}));
  const btn = el('button', { class: 'pv-btn pv-open', 'data-i': i, title: 'Listen to this track',
    onclick: ev => { ev.stopPropagation(); startPreview(i, slot); } });
  setBtn(btn, 'play', 'Preview');
  return el('div', { class: 'pvrow' }, btn, slot);
}
function syncButtons() {
  const playing = pv.idx != null && !pv.audio.paused;
  document.querySelectorAll('.pv-open').forEach(b => {
    const active = Number(b.dataset.i) === pv.idx;
    b.classList.toggle('active', active);
    if (active) setBtn(b, playing ? 'pause' : 'play', playing ? 'Pause' : 'Play'); else setBtn(b, 'play', 'Preview');
  });
  if (pv.playBtn) setBtn(pv.playBtn, playing ? 'pause' : 'play');
}
function setStatus(text, bad) { if (pv.status) { pv.status.textContent = text || ''; pv.status.classList.toggle('bad', !!bad); } }
const duration = () => pv.data ? pv.data.duration : (isFinite(pv.audio.duration) ? pv.audio.duration : 0);

function ensureWidget() {
  if (pv.el) return;
  pv.canvas = el('canvas', { class: 'pv-canvas' });
  pv.canvas.style.height = (WAVEFORM ? 64 : 30) + 'px';
  pv.playBtn = el('button', { class: 'pv-btn pv-play', title: 'Play / pause', onclick: togglePlay });
  setBtn(pv.playBtn, 'play');
  const closeBtn = el('button', { class: 'pv-btn', title: 'Close the preview', onclick: () => stopPreview() });
  setBtn(closeBtn, 'close');
  pv.time = el('span', { class: 'pv-time' }, '0:00 / 0:00');
  pv.status = el('span', { class: 'pv-status' }, '');
  pv.el = el('div', { class: 'pv' },
    el('div', { class: 'pv-top' }, pv.playBtn, pv.time, pv.status, closeBtn),
    pv.canvas);

  const seek = ev => {
    const r = pv.canvas.getBoundingClientRect(), d = duration();
    if (d) pv.audio.currentTime = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * d;
    drawFrame();
  };
  pv.canvas.addEventListener('pointerdown', ev => { pv.seeking = true; pv.canvas.setPointerCapture(ev.pointerId); seek(ev); });
  pv.canvas.addEventListener('pointermove', ev => { if (pv.seeking) seek(ev); });
  pv.canvas.addEventListener('pointerup', () => { pv.seeking = false; });
  new ResizeObserver(() => { pv.base = null; drawFrame(); }).observe(pv.canvas);

  const loop = () => { drawFrame(); pv.raf = pv.audio.paused ? 0 : requestAnimationFrame(loop); };
  pv.audio.addEventListener('play', () => { syncButtons(); cancelAnimationFrame(pv.raf); pv.raf = requestAnimationFrame(loop); });
  for (const ev of ['pause', 'ended', 'seeked', 'loadedmetadata']) pv.audio.addEventListener(ev, () => { syncButtons(); drawFrame(); });
  pv.audio.addEventListener('error', async () => {
    if (pv.idx == null || !pv.audio.getAttribute('src') || pv.fileError) return;
    const token = pv.token, code = pv.audio.error ? pv.audio.error.code : 0;
    let msg = null;
    try {                                  // ask the server why: file missing, protected, unreadable...
      const r = await fetch('/audio/' + pv.idx, { headers: { Range: 'bytes=0-0' } });
      if (!r.ok) { try { msg = (await r.json()).error; } catch (_) {} msg = msg || 'The server answered ' + r.status; }
    } catch (_) { msg = 'The app server does not answer. Is the terminal still running it?'; }
    if (token !== pv.token) return;
    if (!msg && !pv.audio.src.startsWith('blob:') && !pv.tried) return loadAsBlob(pv.idx, token);
    if (!msg) msg = code === 4 ? "The file was found, but this browser cannot decode it."
                              : "The file was found, but the browser stopped reading it (error " + code + ").";
    setStatus(msg, true);
  });
}

function mountWidget(slot) {
  ensureWidget();
  slot.append(pv.el);
  pv.marks = marksOf(slot);
  pv.base = null;
}
function togglePlay() {
  if (pv.idx == null) return;
  if (pv.audio.paused) {
    if (pv.audio.ended) pv.audio.currentTime = 0;
    pv.audio.play().catch(onPlayError);
  } else pv.audio.pause();
}
function onPlayError(e) {
  if (e && e.name === 'AbortError') return;      // switched track while loading: not a problem
  if (e && e.name === 'NotSupportedError' && !pv.tried && !pv.audio.src.startsWith('blob:'))
    return loadAsBlob(pv.idx, pv.token);         // streaming failed: read the whole file instead
  if (!pv.fileError) setStatus("Can't play this file: " + ((e && e.message) || 'unknown error'), true);
}

async function startPreview(i, slot) {
  if (pv.idx === i) { mountWidget(slot); drawFrame(); togglePlay(); syncButtons(); return; }
  const token = ++pv.token;
  pv.idx = i;
  mountWidget(slot);
  pv.audio.pause();
  pv.data = pv.cache.get(i) || null; pv.fileError = null;
  setStatus(pv.data || !WAVEFORM ? '' : 'Loading waveform...');
  clearTimeout(pv.stallTimer); pv.tried = false; releaseBlob();
  pv.audio.src = '/audio/' + i;
  pv.audio.play().catch(onPlayError);
  // if the browser has not even opened the stream after 2.5 s, read the whole file instead
  pv.stallTimer = setTimeout(() => { if (token === pv.token && pv.audio.readyState < 1) loadAsBlob(i, token); }, 2500);
  syncButtons(); drawFrame();
  if (WAVEFORM && !pv.data) {
    try {
      const d = await analyseWave(i);
      if (token !== pv.token) return;
      pv.cache.set(i, d); pv.data = d; pv.base = null; setStatus('');
    } catch (e) {
      if (token !== pv.token) return;
      pv.fileError = e.message; setStatus(e.message, true);
    }
    drawFrame();
  }
}
function releaseBlob() { if (pv.blobUrl) { URL.revokeObjectURL(pv.blobUrl); pv.blobUrl = null; } }
// Fallback: fetch the whole file and play it from memory (works when streaming does not)
async function loadAsBlob(i, token) {
  if (pv.tried || i == null) return;
  pv.tried = true;
  setStatus('Reading the file...');
  try {
    const r = await fetch('/audio/' + i);
    if (token !== pv.token) return;
    if (!r.ok) {
      let m = null; try { m = (await r.json()).error; } catch (_) {}
      pv.fileError = m || 'The server answered ' + r.status; setStatus(pv.fileError, true); return;
    }
    const blob = await r.blob();
    if (token !== pv.token) return;
    releaseBlob(); pv.blobUrl = URL.createObjectURL(blob);
    pv.audio.src = pv.blobUrl; setStatus('');
    pv.audio.play().catch(onPlayError);
    clearTimeout(pv.stallTimer);
    pv.stallTimer = setTimeout(() => {
      if (token === pv.token && pv.audio.readyState < 1)
        setStatus('The file was read (' + (blob.size / 1e6).toFixed(1) + ' MB, type ' + (blob.type || 'unknown') +
                  ') but the browser cannot open it.', true);
    }, 3000);
  } catch (e) { if (token === pv.token) setStatus('Could not read the file: ' + e.message, true); }
}
function stopPreview() {
  clearTimeout(pv.stallTimer); releaseBlob();
  pv.token++;
  pv.idx = null; pv.data = null; pv.fileError = null;
  cancelAnimationFrame(pv.raf);
  pv.audio.pause(); pv.audio.removeAttribute('src'); pv.audio.load();
  if (pv.el) pv.el.remove();
  syncButtons();
}
// after the lists are redrawn: put the player back under its track, or stop if it is gone
function remountPreview() {
  if (pv.idx == null) { syncButtons(); return; }
  const q = '.pv-slot[data-i="' + pv.idx + '"]';
  const slot = document.querySelector('#setlist ' + q) || document.querySelector('#opts ' + q);
  if (slot) { mountWidget(slot); drawFrame(); syncButtons(); } else stopPreview();
}

// ---- waveform: decode the file in the browser and measure bass / mids / highs per slice ----
async function analyseWave(i) {
  const r = await fetch('/audio/' + i);
  if (!r.ok) {
    let m = 'Could not load the audio file';
    try { m = (await r.json()).error || m; } catch (_) {}
    throw new Error(m);
  }
  const raw = await r.arrayBuffer();
  const Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  let ab;
  try { ab = await new Ctx(1, 1, 11025).decodeAudioData(raw); }
  catch (_) { throw new Error('No waveform: this browser cannot read this audio format.'); }
  const N = 1600, n = ab.length, fs = ab.sampleRate, nc = ab.numberOfChannels;
  const ch = []; for (let c = 0; c < nc; c++) ch.push(ab.getChannelData(c));
  const a1 = 1 - Math.exp(-2 * Math.PI * 200 / fs), a2 = 1 - Math.exp(-2 * Math.PI * 2000 / fs);
  let l1 = 0, l2 = 0;
  const pk = new Float32Array(N), eL = new Float32Array(N), eM = new Float32Array(N), eH = new Float32Array(N);
  for (let b = 0; b < N; b++) {
    const s0 = Math.floor(b * n / N), s1 = Math.floor((b + 1) * n / N);
    let p = 0, sl = 0, sm = 0, sh = 0;
    for (let k = s0; k < s1; k++) {
      let v = 0; for (let c = 0; c < nc; c++) v += ch[c][k]; v /= nc;
      l1 += a1 * (v - l1); l2 += a2 * (v - l2);
      const mi = l2 - l1, hi = v - l2, av = v < 0 ? -v : v;
      if (av > p) p = av;
      sl += l1 * l1; sm += mi * mi; sh += hi * hi;
    }
    const cnt = Math.max(1, s1 - s0);
    pk[b] = p; eL[b] = Math.sqrt(sl / cnt); eM[b] = Math.sqrt(sm / cnt); eH[b] = Math.sqrt(sh / cnt);
  }
  const pct = (arr, q) => Float32Array.from(arr).sort()[Math.min(arr.length - 1, Math.floor(q * arr.length))] || 1e-9;
  const aN = pct(pk, 0.98), lN = pct(eL, 0.95), mN = pct(eM, 0.95), hN = pct(eH, 0.95);
  const amp = new Float32Array(N), rgb = new Uint8Array(N * 3);
  for (let b = 0; b < N; b++) {
    // squaring lets the strongest band win, so the colours stay clear instead of blending to grey
    const l = Math.pow(eL[b] / lN, 2), m = Math.pow(eM[b] / mN, 2), h = 0.6 * Math.pow(eH[b] / hN, 2), sum = l + m + h + 1e-9;
    rgb[b * 3]     = Math.round((l * 40  + m * 255 + h * 235) / sum);   // bass = blue, mids = amber, highs = white
    rgb[b * 3 + 1] = Math.round((l * 110 + m * 160 + h * 240) / sum);
    rgb[b * 3 + 2] = Math.round((l * 255 + m * 30  + h * 255) / sum);
    amp[b] = Math.pow(Math.min(1, pk[b] / aN), 0.85);
  }
  return { amp, rgb, duration: ab.duration };
}

// ---- drawing -------------------------------------------------------------------------------
function buildBase() {
  const W = pv.canvas.width, H = pv.canvas.height, d = pv.data;
  const off = document.createElement('canvas'); off.width = W; off.height = H;
  const c = off.getContext('2d');
  c.fillStyle = 'rgba(255,255,255,0.05)'; c.fillRect(0, Math.floor(H / 2), W, 1);
  if (!d) { c.fillStyle = 'rgba(255,255,255,0.13)'; c.fillRect(0, Math.round(H / 2 - H * 0.16), W, Math.round(H * 0.32)); }   // plain seek bar
  if (d) {
    const N = d.amp.length;
    for (let x = 0; x < W; x++) {
      const b = Math.min(N - 1, Math.floor(x / W * N)), hh = Math.max(1, d.amp[b] * (H / 2 - 2));
      c.fillStyle = 'rgb(' + d.rgb[b * 3] + ',' + d.rgb[b * 3 + 1] + ',' + d.rgb[b * 3 + 2] + ')';
      c.fillRect(x, H / 2 - hh, 1, hh * 2);
    }
  }
  pv.base = off;
}
function drawFrame() {
  if (pv.idx == null || !pv.canvas || !pv.canvas.isConnected) return;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(60, Math.round(pv.canvas.clientWidth * dpr)), h = Math.round((WAVEFORM ? 64 : 30) * dpr);
  if (pv.canvas.width !== w || pv.canvas.height !== h) { pv.canvas.width = w; pv.canvas.height = h; pv.base = null; }
  if (!pv.base) buildBase();
  const c = pv.canvas.getContext('2d'), W = pv.canvas.width, H = pv.canvas.height;
  const dur = duration(), cur = pv.audio.currentTime || 0;
  const X = t => dur ? Math.min(W, Math.max(0, t / dur * W)) : 0;
  c.clearRect(0, 0, W, H);
  c.drawImage(pv.base, 0, 0);
  const px = X(cur);
  c.fillStyle = 'rgba(12,14,18,0.55)'; c.fillRect(0, 0, px, H);          // already played: dimmed
  const m = pv.marks;
  if (m && dur) {
    if (m.in != null && m.leave != null) { c.fillStyle = 'rgba(45,212,167,0.16)'; c.fillRect(X(m.in), 0, X(m.leave) - X(m.in), H); }
    const mark = (t, color, text) => {
      if (t == null) return;
      const mx = X(t);
      c.fillStyle = color; c.fillRect(Math.round(mx), 0, Math.max(1, Math.round(dpr)), H);
      c.font = Math.round(10 * dpr) + 'px -apple-system, sans-serif';
      const tw = c.measureText(text).width;
      c.fillText(text, mx + tw + 8 * dpr > W ? mx - tw - 4 * dpr : mx + 4 * dpr, 11 * dpr);
    };
    mark(m.in, '#2dd4a7', 'START NEXT'); mark(m.leave, '#2dd4a7', 'LEAVE'); mark(m.drop, '#ffffff', 'DROP');
  }
  c.fillStyle = '#ffffff'; c.fillRect(Math.round(px) - 1, 0, Math.max(2, Math.round(1.5 * dpr)), H);   // playhead
  pv.time.textContent = fmt(cur) + ' / ' + fmt(dur);
}

// ---- initialize: XML analysis + pairing ------------------------------------
let initTimer = null;
function renderInit(st) {
  const info = $('#initInfo'), btn = $('#initBtn'), meter = $('#initMeter');
  const s = st.summary;
  info.className = 'info';
  meter.classList.add('hidden');
  btn.disabled = st.state === 'running';
  btn.textContent = s ? 'Initialize again' : 'Initialize';
  if (st.state === 'running') {
    const pct = st.total ? Math.round(100 * st.done / st.total) : 0;
    info.textContent = st.step + (st.total ? ` (${st.done} / ${st.total})` : '...');
    meter.classList.remove('hidden');
    meter.firstChild.style.width = pct + '%';
    return;
  }
  if (st.state === 'error') {
    info.classList.add('bad');
    info.textContent = 'Initialization failed: ' + st.error;
    return;
  }
  if (!s) {
    info.textContent = 'Not done yet. Reads your XML, checks that every audio file is found and ' +
      'stores the best matches of each track in the Pairing folder.';
    return;
  }
  const a = s.audio, miss = a.missing + a.ambiguous;
  let text = 'Done ' + s.created.replace('T', ' ') + ' - ' + s.tracks + ' tracks, ' + s.pairs +
    ' pairs, ' + s.audio_found + ' audio files found';
  if (miss) text += ', ' + miss + ' not found (see audio_files.csv)';
  if (s.audio_protected) text += ', ' + s.audio_protected + ' protected';
  text += '. Saved in ' + s.folder;
  if (s.stale) {
    info.classList.add('stale');
    text += '. Your XML changed since: restart the app, then initialize again.';
  }
  info.textContent = text;
}
async function pollInit() {
  clearTimeout(initTimer);
  try {
    const st = await (await fetch('/api/init')).json();
    renderInit(st);
    if (st.state === 'running') initTimer = setTimeout(pollInit, 600);
  } catch (e) { $('#initInfo').textContent = 'Could not read the status: ' + e.message; }
}
$('#initBtn').addEventListener('click', async () => {
  $('#initBtn').disabled = true;
  try { renderInit(await api('/api/init', {})); } catch (e) { showError(e.message); }
  pollInit();
});
pollInit();

// ---- boot -----------------------------------------------------------------
fetch('/api/tracks').then(r => r.json()).then(list => {
  tracks = list;
  tracks.forEach(t => t.hay = (t.artist + ' ' + t.name).toLowerCase());
  $('#count').textContent = tracks.length + ' tracks in your library';
}).catch(e => showError('Could not load your library: ' + e.message));
</script>
<script src="/ui/tools.js"></script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
