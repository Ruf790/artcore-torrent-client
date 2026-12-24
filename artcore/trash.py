"""Removing a torrent's files to the Recycle Bin (1.0.65).

plan()  — decides what goes: the torrent's folder as one item when nothing else is in it, otherwise only
          the torrent's own files. Files another torrent in the client uses are left alone.
send()  — moves them. QFile.moveToTrash refuses (instead of erasing for good) when a file cannot be
          recycled: no Recycle Bin on the drive, or the file does not fit into it."""
from __future__ import annotations

import os
import time


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _inside(rel: str) -> bool:
    """A relative path that stays below the save folder."""
    r = os.path.normpath(rel)
    return bool(rel) and not os.path.isabs(r) and not os.path.splitdrive(r)[0] \
        and r != "." and r.split(os.sep)[0] != ".."


def plan(save_path: str, rels: list[str], keep: set[str] = frozenset()) -> tuple[list[str], list[str], int]:
    """→ (paths to recycle, folders to remove afterwards if they are empty, files kept for other torrents)."""
    own, kept = {}, 0
    for rel in rels:
        if not _inside(rel):
            continue
        p = os.path.normpath(os.path.join(save_path, rel))
        if not os.path.lexists(p) or os.path.isdir(p):
            continue
        if _norm(p) in keep:
            kept += 1
            continue
        own[_norm(p)] = (p, os.path.normpath(rel))
    if not own:
        return [], [], kept

    by_root: dict[str, list[tuple[str, str]]] = {}
    out: list[str] = []
    for p, rel in own.values():
        parts = rel.split(os.sep)
        if len(parts) > 1:
            by_root.setdefault(parts[0], []).append((p, rel))
        else:
            out.append(p)
    prune: list[str] = []
    for root, files in by_root.items():
        folder = os.path.join(os.path.normpath(save_path), root)
        if not os.path.islink(folder) and _only(folder, own):
            out.append(folder)
            continue
        out += [p for p, _ in files]
        dirs = set()
        for _, rel in files:
            d = os.path.dirname(rel)
            while d:
                dirs.add(os.path.join(os.path.normpath(save_path), d))
                d = os.path.dirname(d)
        prune += sorted(dirs, key=len, reverse=True)          # the deepest first
    return out, prune, kept


def _only(folder: str, own: dict) -> bool:
    """Everything below `folder` belongs to the torrent."""
    def fail(e):
        raise e
    try:
        for base, dirs, names in os.walk(folder, onerror=fail):
            if any(os.path.islink(os.path.join(base, d)) for d in dirs):
                return False
            if any(_norm(os.path.join(base, n)) not in own for n in names):
                return False
    except OSError:                       # a folder we may not read: don't guess
        return False
    return True


def _move(path: str) -> bool:
    from PySide6.QtCore import QFile
    res = QFile.moveToTrash(path)
    return bool(res[0] if isinstance(res, tuple) else res)


def send(paths: list[str], prune: list[str] = (), cancelled=lambda: False, wait: float = 20.0, move=_move) -> list[str]:
    """Blocking (run it in a thread). libtorrent closes its files a moment after the torrent is removed,
    so a locked file is retried for `wait` seconds. Returns what stayed on the disk."""
    left = list(paths)
    end = time.monotonic() + wait
    while left and not cancelled():
        left = [p for p in left if os.path.lexists(p) and not (move(p) and not os.path.lexists(p))]
        if not left or time.monotonic() >= end:
            break
        time.sleep(0.5)
    if not cancelled():
        for d in prune:
            try:
                os.rmdir(d)               # only an empty folder can go
            except OSError:
                pass
    return left
