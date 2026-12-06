"""
paths.py - Where everything lives. The only place that knows the folder layout.

  DJ-Set-Track-Analyser/
    Set_app.py          start here
    Database.xml        your Rekordbox export
    src/                all the other scripts
    Pairing/            output of the "Initialize" button (pairs.csv, analysis.json, ...)
    Classification/     vibes.csv + one folder per vibe
    Sets/               sets exported from the app
    Acapellas/          vocals extracted by src/extract_acapellas.py (and the app)
    Instrumentals/      instrumentals, when you ask for them
    Scraping/           sets and tracklists found by src/dig_sets.py (sets.json, tracks.csv)
    Music/              your own copy of your music (src/copy_music.py fills it), read first
    settings.json       choices made in the app, such as the Music folder (kept on your computer)
"""
import os

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC_DIR)                      # the project folder (contains Set_app.py)
PAIRING_DIR = os.path.join(ROOT, "Pairing")
CLASSIFICATION_DIR = os.path.join(ROOT, "Classification")
SETS_DIR = os.path.join(ROOT, "Sets")
ACAPELLAS_DIR = os.path.join(ROOT, "Acapellas")
SCRAPING_DIR = os.path.join(ROOT, "Scraping")
INSTRUMENTALS_DIR = os.path.join(ROOT, "Instrumentals")
MUSIC_DIR = os.path.join(ROOT, "Music")
SETTINGS_FILE = os.path.join(ROOT, "settings.json")

HOME = os.path.expanduser("~")
# Where the Music app (and iTunes before it) keeps its files. Newer macOS versions name the folder
# "Media.localized" (Finder shows it as "Media").
APPLE_MUSIC_FOLDERS = [
    os.path.join(HOME, "Music", "Music", "Media.localized", "Music"),
    os.path.join(HOME, "Music", "Music", "Media", "Music"),
    os.path.join(HOME, "Music", "iTunes", "iTunes Media", "Music"),
]
