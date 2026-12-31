"""Shared ArchiveBuilder runtime. Keep game-specific features in builder/game."""
import sys

VERSION = "0.7.3"
MIN_PYTHON = (3, 12)
PYTHON_MINIMUM = '.'.join(map(str, MIN_PYTHON))
PYTHON_RECOMMENDED = '3.14'

SITE_CONFIG = 'archive.toml'
SITE_ENTRY = 'builder/game/__init__.py'
ARCHIVE_ENTRY = 'builder/archive.py'
LAUNCHERS = (ARCHIVE_ENTRY, '建置網站.cmd', '開啟網站.cmd')


def require_python():
    if sys.version_info < MIN_PYTHON:
        raise SystemExit(f'Python {PYTHON_MINIMUM}+ required, found {sys.version.split()[0]} ({sys.executable})')
