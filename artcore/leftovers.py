"""Files in the download folders that belong to no torrent in the client (1.0.66). Only looks — nothing here
deletes anything. A folder is reported as one item when nothing below it is in use."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

JUNK = {"thumbs.db", "desktop.ini", ".ds_store"}                    # not worth a line of their own
SYSTEM = {"$recycle.bin", "system volume information", "recovery", "$winreagent", "config.msi", "found.000",
          "windows", "program files", "program files (x86)", "programdata", "users", "perflogs",
          "lost+found", ".trash", ".trash-1000"}


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def is_drive(p: str) -> bool:
    p = os.path.abspath(p)
    return os.path.dirname(p) == p


@dataclass
class Used:
    """What the client needs: single files, and folders that are taboo as a whole."""
    files: set[str] = field(default_factory=set)
    folders: set[str] = field(default_factory=set)

    def file(self, p: str) -> bool:
        n = norm(p)
        return n in self.files or n in self.folders


@dataclass
class Item:
    path: str
    is_dir: bool
    size: int = 0
    files: int = 0
    mtime: float = 0.0


@dataclass
class _Node:
    used: bool = False              # something below must stay (or could not be looked at)
    size: int = 0
    files: int = 0
    mtime: float = 0.0
    items: list = field(default_factory=list)


def _walk(folder: str, used: Used, roots: set[str], stop, tell, top: bool) -> _Node:
    node = _Node()
    if stop():
        node.used = True
        return node
    tell(folder)
    try:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
    except OSError:
        node.used = True
        return node
    drive = top and is_drive(folder)
    for e in entries:
        try:
            low = e.name.lower()
            if low in SYSTEM and (drive or low.startswith("$")):
                node.used = True
                continue
            link = e.is_symlink() or (hasattr(e, "is_junction") and e.is_junction())
            n = norm(e.path)
            if link or n in used.folders or n in roots:       # links lead elsewhere, roots are scanned on their own
                node.used = True
                continue
            if e.is_dir(follow_symlinks=False):
                sub = _walk(e.path, used, roots, stop, tell, False)
                node.size += sub.size
                node.files += sub.files
                node.mtime = max(node.mtime, sub.mtime)
                if sub.used:
                    node.used = True
                    node.items += sub.items
                else:
                    node.items.append(Item(e.path, True, sub.size, sub.files, sub.mtime))
                continue
            if used.file(e.path):
                node.used = True
                continue
            st = e.stat(follow_symlinks=False)
            node.size += st.st_size
            node.files += 1
            node.mtime = max(node.mtime, st.st_mtime)
            if low not in JUNK:
                node.items.append(Item(e.path, False, st.st_size, 1, st.st_mtime))
        except OSError:
            node.used = True
    return node


def scan(folders: list[str], used: Used, stop=lambda: False, tell=lambda p: None) -> list[Item]:
    roots, todo = set(), []
    for f in folders:
        if f and os.path.isdir(f) and norm(f) not in roots:
            roots.add(norm(f))
            todo.append(os.path.normpath(f))
    out: list[Item] = []
    for f in todo:
        if norm(f) in used.folders:
            continue
        out += _walk(f, used, roots - {norm(f)}, stop, tell, True).items
    return out


def still_free(path: str, used: Used) -> bool:
    """Asked again right before recycling: a torrent may have been added in the meantime."""
    n = norm(path)
    if used.file(path) or any(n.startswith(d.rstrip(os.sep) + os.sep) for d in used.folders):
        return False
    if not os.path.lexists(path):
        return False
    if os.path.isdir(path) and not os.path.islink(path):
        return not _walk(path, used, set(), lambda: False, lambda p: None, False).used
    return True


def origin(path: str, history: list[dict]) -> dict | None:
    """The removed torrent (client history) these files came from."""
    n = norm(path)
    for e in history:
        if not e.get("save_path") or not e.get("name"):
            continue
        base = norm(os.path.join(e["save_path"], e["name"]))
        if n == base or n.startswith(base + os.sep):
            return e
    return None
