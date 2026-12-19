"""Only daily limits are user settings. Always read research rules from the repository."""
from scholarradar.pipeline import _read, _save
from scholarradar.prefilter import CONFIG, rank


def active_config(root):
    path = root / "limits.json"
    return {**_read(CONFIG), **(_read(path) if path.exists() else {})}


def read_settings(root):
    config = active_config(root)
    return {key: config[key] for key in ("frontier_budget", "historical_budget", "interests")}


def save_settings(root, settings):
    rank([], settings)
    _save(root / "limits.json", settings)
    return read_settings(root)
