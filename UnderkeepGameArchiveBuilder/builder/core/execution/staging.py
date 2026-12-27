"""Borrow immutable files while preparing an isolated publication tree."""
from pathlib import Path
import os
import shutil


def stage_tree(source, target, *, borrow, ignore=None):
    """Link read-only inputs when possible. Borrowed paths may only be replaced, never edited in place."""
    source = Path(source)

    def stage_file(path, destination):
        original = Path(path)
        if borrow(original.relative_to(source).as_posix()):
            try:
                os.link(original, destination)
                return destination
            except OSError:
                pass
        return shutil.copy2(original, destination)

    return shutil.copytree(source, target, ignore=ignore, copy_function=stage_file)
