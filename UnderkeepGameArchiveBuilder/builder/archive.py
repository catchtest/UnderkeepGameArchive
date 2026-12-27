"""Shared launcher. Site code belongs in game/."""
from pathlib import Path
import sys

if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11+ required")

from core.cli import entry
import game

if __name__ == "__main__":
    entry(Path(__file__).resolve().parents[1], game)
