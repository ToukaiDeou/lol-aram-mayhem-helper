"""Regression suite for ARAM Mayhem Helper."""
import json

from data_engine import ROOT, DataStore


def mayhem_v25():
    """Historical rankings and band coverage are reproducible only against their release."""
    store = DataStore(ROOT/"cache")
    return store._load(json.loads((store.folder/"snapshots/data-v25/latest.json").read_bytes()))
