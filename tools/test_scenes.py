#!/usr/bin/env python3
"""Compatibility entry point; prefer av1an_helper.py tools."""

from pathlib import Path
import sys

# Running a script by filename places tools/, not the project root, on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from av1an_helper_core.test_scenes import main


if __name__ == "__main__":
    raise SystemExit(main())
