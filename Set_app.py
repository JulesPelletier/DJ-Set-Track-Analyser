#!/usr/bin/env python3
"""
set_app.py - Build a DJ set interactively in your browser, one track at a time.

  python3 set_app.py                       (uses Database.xml in this folder)
  python3 set_app.py path/to/Database.xml
  python3 set_app.py --port 9000 --no-browser

Needs rb_compat.py, set_builder.py and transitions.py in the same folder, plus numpy.
Audio analysis (optional checkbox in the page) also needs: python3 -m pip install librosa

How it works:
  1. Search and pick your starting track, and enter how many minutes you will play.
  2. The app suggests 5 tracks that mix well with the last one. Click the one you want.
  3. Repeat until the set covers your time. Export it as a text report and a Rekordbox playlist.

Everything runs on your own computer (127.0.0.1); nothing is uploaded anywhere.
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np

import transitions
from rb_compat import Scorer, label, load_library, resolve_xml
from set_builder import (DEFAULT_PLAY_FRACTION, DEFAULT_SECONDS, Context, next_scores,
                         plan_set, write_playlist_xml)

HERE = os.path.dirname(os.path.abspath(__file__))
SETS_DIR = os.path.join(HERE, "sets")
SUGGESTIONS = 5


class App:
    def __init__(self, xml_path):
        self.xml = xml_path
        self.tracks = load_library(xml_path)
        if not self.tracks:
            sys.exit("No tracks found. Is this a Rekordbox XML export?")
        self.scorer = Scorer(self.tracks)
        self.ctx = Context(self.tracks)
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
                    transitions.location_to_path(t.get("location", "")),
                    t["bpm"], t.get("first_beat", 0.0))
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

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self.send(200, PAGE, "text/html; charset=utf-8")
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
                if self.path == "/api/export":
                    return self.send(200, json.dumps(app.export(payload)))
                self.send(404, json.dumps({"error": "not found"}))
            except Exception as exc:        # show the problem in the page instead of crashing
                self.send(400, json.dumps({"error": f"{type(exc).__name__}: {exc}"}))

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", nargs="?", help="Rekordbox export (default: Database.xml)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    app = App(resolve_xml(args.xml))
    print(f"Loaded {len(app.tracks)} tracks from {app.xml}")

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = HTTPServer(("127.0.0.1", port), make_handler(app))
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
<title>DJ Set Builder</title>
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
  .opts button.opt-card { text-align:left; padding:12px 14px; width:100%; }
  .opts button.opt-card .ttl { font-size:15px; }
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
</style>
</head>
<body>
<header><h1>DJ Set Builder</h1><span id="count"></span></header>
<main>
  <div id="err" class="err hidden"></div>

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
  document.querySelectorAll('#build button').forEach(b => b.disabled = true);
  try { last = await api('/api/suggest', settings()); render(); }
  catch (e) { showError(e.message); }
  busy = false;
  spin.classList.add('hidden');
  document.querySelectorAll('#build button').forEach(b => b.disabled = false);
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
      opts.append(el('button', { class: 'opt-card', onclick: () => pick(s.i) },
        el('span', { class: 'scorepill' }, 'match ' + s.score.toFixed(2)),
        el('div', { class: 'ttl' }, s.name),
        el('div', { class: 'sub' }, s.artist || 'Unknown artist'),
        chip(s.key, 'key'), chip(s.relation, s.relation === 'same key' || s.relation === 'adjacent key' ? 'good' : ''),
        chip(s.bpm + ' BPM' + diff), s.genre ? chip(s.genre) : null));
    });
    if (r.message) opts.append(el('div', { class: 'empty' }, r.message));
  }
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

// ---- boot -----------------------------------------------------------------
fetch('/api/tracks').then(r => r.json()).then(list => {
  tracks = list;
  tracks.forEach(t => t.hay = (t.artist + ' ' + t.name).toLowerCase());
  $('#count').textContent = tracks.length + ' tracks in your library';
}).catch(e => showError('Could not load your library: ' + e.message));
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
