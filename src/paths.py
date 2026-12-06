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
