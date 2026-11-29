"""Synthetic replay configuration for the public demonstration."""
from .config import DATA_DIR

FRONT_SYSTEM = "demo-shared-loop"
FRONT_NOTICE = "demo-maintenance-notice"
FRONT_KNOWLEDGE = "demo-shared-heating-guide"
BOOTSTRAP = {"S01": ["demo-boiler-report"], "S04": ["demo-front-report"]}


def snapshot_path():
    return DATA_DIR / "public-replay.json"
