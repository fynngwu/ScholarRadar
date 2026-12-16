"""Web screening preferences layered over the existing priority catalog."""

from copy import deepcopy
from pathlib import Path

from scholarradar.pipeline import _read, _save
from scholarradar.prefilter import CONFIG, PROFILE, rank


FIELDS = ("frontier_budget", "historical_budget", "exploration_fraction", "minimum_relevance", "weights")


def config_path(root):
    return Path(root) / ("settings.json" if PROFILE == "aad" else f"settings-{PROFILE}.json")


def active_config(root):
    custom = config_path(root)
    return custom if custom.is_file() else CONFIG


def read_settings(root):
    config = _read(active_config(root))
    return {key: config[key] for key in FIELDS}


def save_settings(root, settings):
    config = deepcopy(_read(active_config(root)))
    if not 0 <= settings["frontier_budget"] <= 30 or not 0 <= settings["historical_budget"] <= 20:
        raise ValueError("前沿与历史配额分别不得超过 30 和 20 篇")
    config.update(settings, daily_budget=settings["frontier_budget"] + settings["historical_budget"])
    rank([], config)
    path = config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _save(path, config)
    return {key: config[key] for key in FIELDS}
