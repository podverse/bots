#!/usr/bin/env python3
"""Create or update the MetaBoost bots Element rooms and space."""

import sys
from pathlib import Path

from room_sync import run_cli

DEFAULT_MANIFEST = Path(__file__).resolve().parents[1] / "docs" / "bot-rooms" / "metaboost.json"

if __name__ == "__main__":
    sys.exit(run_cli(DEFAULT_MANIFEST))
