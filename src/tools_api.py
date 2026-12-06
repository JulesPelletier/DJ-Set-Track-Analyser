"""
tools_api.py - What the landing page of the app can do besides building sets.

  Extract acapellas : pick tracks from your Rekordbox library or from your whole Music folder and
                      extract their vocals (extract_acapellas.py), in the background.
  Dig sets          : find DJ sets on SoundCloud and their tracklists (dig_sets.py), in the background.

The Tools class is used by Set_app.py: each method answers one request of the page.
"""
import importlib.util
import json
import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import audiofiles
import dig_sets
import extract_acapellas
import paths
from jobs import Job

FORMATS = ("wav", "flac", "mp3", "aiff")


def _has(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _int(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


class Tools:
    def __init__(self, app):
        self.app = app
        self.acap_job = Job()
        self.dig_job = Job()
        self._items = {}           # source -> list of items (see _build_items)

    # --- small summary for the landing page ---------------------------------------------------
    def deps(self):
        return {"ffmpeg": bool(shutil.which("ffmpeg")),
                "audio_separator": _has("audio_separator"),
                "yt_dlp": _has("yt_dlp"),
                "shazamio": _has("shazamio")}

    def _acapellas_made(self):
        try:
            return sum(1 for n in os.listdir(paths.ACAPELLAS_DIR) if "(Acapella)." in n)
        except OSError:
            return 0

    def _sets_saved(self):
        try:
            with open(os.path.join(paths.SCRAPING_DIR, "sets.json"), encoding="utf-8") as fh:
                return len(json.load(fh))
        except (OSError, ValueError):
            return 0

    def home(self):
        loc = audiofiles.locator()
        return {"tracks": len(self.app.tracks), "music_folders": loc.folders, "problems": loc.problems,
                "acapellas": self._acapellas_made(), "sets_saved": self._sets_saved()}

    def music_folder(self):
        loc = audiofiles.locator()
        return {"chosen": audiofiles.saved_folder(), "folders": loc.folders, "problems": loc.problems,
                "walk_errors": loc.walk_errors[:3], "help": audiofiles.PERMISSION_HELP}

    def set_music_folder(self, payload):
        """Use another Music folder (empty: back to the usual places). Raises with the reason
        (missing, blocked by macOS...) if the folder cannot be read."""
        audiofiles.choose_folder(str(payload.get("folder") or ""))
        self._items.clear()                       # the track lists must be built again
        return self.music_folder()

    # --- acapellas: the list of tracks ---------------------------------------------------------
    def _build_items(self, source):
        """[{id, artist, name, path, status, stem}] for 'library' (the Rekordbox XML, files located
        through your Music folder when the XML path is wrong) or 'folder' (every audio file found
        in your Music folder)."""
        items = []
        if source == "folder":
            loc = audiofiles.locator()
            loc.build()
            seen = set()
            for files in loc.by_name.values():
                seen.update(files)
            for path in sorted(seen, key=str.lower):
                rel = loc._relative(path).lstrip(os.sep).split(os.sep)
                stem = os.path.splitext(rel[-1])[0]
                name = re.sub(r"^(\d{1,3}[-.]\s*)?\d{1,3}[\s._-]+", "", stem).strip() or stem
                items.append({"artist": rel[-3] if len(rel) >= 3 else "", "name": name, "path": path,   # Music/Artist/Album/file
                              "status": "protected" if audiofiles.is_protected(path) else "ready"})
        else:
            for t in self.app.tracks:
                path, how = audiofiles.locate(t)
                status = ("missing" if how in ("missing", "ambiguous")
                          else "protected" if audiofiles.is_protected(path) else "ready")
                items.append({"artist": t["artist"], "name": t["name"], "path": path, "status": status})
        ready = [Path(i["path"]) for i in items if i["status"] == "ready"]
        stems = extract_acapellas.unique_stems(ready)
        for n, item in enumerate(items):
            item["id"] = n
            item["stem"] = stems.get(Path(item["path"]))
        return items

    def _source_items(self, source, rescan=False):
        source = "folder" if source == "folder" else "library"
        if rescan or source not in self._items:
            self._items[source] = self._build_items(source)
        return source, self._items[source]

    def acapella_list(self, query):
        source, items = self._source_items(query.get("source", "folder"), query.get("rescan") == "1")
        ext = query.get("format", "wav") if query.get("format") in FORMATS else "wav"
        out = Path(paths.ACAPELLAS_DIR)
        existing = set()
        for folder in (out, out / "_no_vocals"):
            try:
                existing.update(os.listdir(folder))
            except OSError:
                pass
        rows = []
        for i in items:
            done = bool(i["stem"]) and f"{i['stem']} (Acapella).{ext}" in existing
            rows.append([i["id"], i["artist"], i["name"], i["status"], done])
        info = self.music_folder()
        return {"source": source, "format": ext, "out": str(out), "rows": rows, "deps": self.deps(),
                "folders": info["folders"], "problems": info["problems"], "chosen": info["chosen"],
                "walk_errors": info["walk_errors"], "help": info["help"]}

    def acapella_start(self, payload):
        source, items = self._source_items(payload.get("source", "folder"))
        ext = payload.get("format") if payload.get("format") in FORMATS else "wav"
        ids = payload.get("ids") or []
        chosen = [items[i] for i in ids if isinstance(i, int) and 0 <= i < len(items)
                  and items[i]["status"] == "ready"]
        if not chosen:
            raise ValueError("Select at least one track that is ready.")
        todo = [(Path(i["path"]), i["stem"]) for i in chosen]
        started = self.acap_job.start(self._run_acapellas, todo, ext, bool(payload.get("instrumentals")),
                                      bool(payload.get("overwrite")))
        if not started:
            raise ValueError("An extraction is already running.")
        return self.acap_job.status()

    def _run_acapellas(self, job, todo, ext, instrumentals, overwrite):
        return extract_acapellas.extract(
            todo, Path(paths.ACAPELLAS_DIR), Path(paths.INSTRUMENTALS_DIR), ext=ext,
            instrumentals=instrumentals, overwrite=overwrite, log=job.log, progress=job.progress,
            cancelled=lambda: job.cancelled)

    # --- dig sets ----------------------------------------------------------------------------
    def _artists_file(self):
        return os.path.join(paths.SCRAPING_DIR, "artists.txt")

    def dig_info(self):
        try:
            with open(self._artists_file(), encoding="utf-8") as fh:
                artists = fh.read()
        except OSError:
            artists = ""
        return {"deps": self.deps(), "artists": artists, "out": paths.SCRAPING_DIR,
                "defaults": {"min_minutes": 40, "max_sets": 5}}

    def dig_start(self, payload):
        artists = [a.strip() for a in str(payload.get("artists", "")).splitlines()
                   if a.strip() and not a.strip().startswith("#")]
        urls = [u.strip() for u in str(payload.get("sets", "")).splitlines() if u.strip()]
        if not artists and not urls:
            raise ValueError("Enter at least one artist or one set URL.")
        args = SimpleNamespace(
            identify=bool(payload.get("identify")), force_identify=False,
            min_minutes=_int(payload.get("min_minutes"), 40, 1, 600),
            max_sets=_int(payload.get("max_sets"), 5, 1, 100), scan=50, step=45, clip=12, pause=1.5,
            out=paths.SCRAPING_DIR, keep_audio=False, refresh=bool(payload.get("refresh")))
        if artists:                              # keep the list for next time (and for the command line)
            os.makedirs(paths.SCRAPING_DIR, exist_ok=True)
            with open(self._artists_file(), "w", encoding="utf-8") as fh:
                fh.write("\n".join(artists) + "\n")
        if not self.dig_job.start(self._run_dig, artists, urls, args):
            raise ValueError("A search is already running.")
        return self.dig_job.status()

    def _run_dig(self, job, artists, urls, args):
        dig_sets.configure_run(job.log, job.check, job.progress)
        try:
            return dig_sets.run(artists, urls, args)
        finally:
            dig_sets.configure_run()

    def dig_results(self):
        try:
            with open(os.path.join(paths.SCRAPING_DIR, "sets.json"), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {"sets": [], "out": paths.SCRAPING_DIR}
        sets = [{"title": s.get("title"), "uploader": s.get("uploader"), "url": s.get("url"),
                 "duration": s.get("duration"), "date": s.get("upload_date"),
                 "source": s.get("tracklist_source"), "tracklist": s.get("tracklist") or []}
                for s in data]
        return {"sets": sets, "out": paths.SCRAPING_DIR}

    # --- routing (called by Set_app.py) ---------------------------------------------------------
    def get(self, route, query):
        if route == "/api/home":
            return self.home()
        if route == "/api/acapellas":
            return self.acapella_list(query)
        if route == "/api/acapellas/status":
            return self.acap_job.status()
        if route == "/api/music-folder":
            return self.music_folder()
        if route == "/api/dig":
            return self.dig_info()
        if route == "/api/dig/status":
            return self.dig_job.status()
        if route == "/api/dig/results":
            return self.dig_results()
        return None

    def post(self, route, payload):
        if route == "/api/music-folder":
            return self.set_music_folder(payload)
        if route == "/api/acapellas/start":
            return self.acapella_start(payload)
        if route == "/api/acapellas/cancel":
            self.acap_job.cancel()
            return self.acap_job.status()
        if route == "/api/dig/start":
            return self.dig_start(payload)
        if route == "/api/dig/cancel":
            self.dig_job.cancel()
            return self.dig_job.status()
        return None
