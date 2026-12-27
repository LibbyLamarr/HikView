"""Folder locations. Kept free of heavy imports for the TV mode supervisor."""

import os
from pathlib import Path


def get_config_dir() -> Path:
    """Return the user configuration directory for HikView."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "HikView"
    else:
        base = Path.home() / ".hikview"
    base.mkdir(parents=True, exist_ok=True)
    return base
