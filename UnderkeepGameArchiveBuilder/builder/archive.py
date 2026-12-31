"""Shared launcher. Site code belongs in game/."""
from pathlib import Path
import sys

from core import require_python

require_python()
if __name__ == '__main__' and sys.argv[1:] == ['--check-python']:
    print(f'Python {sys.version.split()[0]} ({sys.executable})')
    raise SystemExit(0)

from core.cli import entry
import game

if __name__ == "__main__":
    entry(Path(__file__).resolve().parents[1], game)
