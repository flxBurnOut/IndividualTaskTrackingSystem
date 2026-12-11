"""Inspect a lexical path before resolution can hide a symbolic link or junction."""
from pathlib import Path


def first_link(path, *, parents=True, stop_before=None):
    path = Path(path)
    candidates = (path, *path.parents) if parents else (path,)
    for part in candidates:
        if part == stop_before:
            break
        if part.is_symlink() or part.is_junction():
            return part
    return None
