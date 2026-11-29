""".torrent editor: change a .torrent file without adding it to the client.

Outside "info" (trackers, web seeds, comment, created by, creation date) nothing changes the info hash:
the edited file is the same torrent. Inside "info" (name, source, private) every change makes a new
torrent with a new hash — the window says so and shows the new hash before saving.

The bencode reader keeps the exact bytes of "info": when nothing inside it was touched, those bytes go
back into the file as they were (even a non-canonical "info" keeps its hash). Unknown keys stay.
"""
from __future__ import annotations

import hashlib
import os
import time

# ── bencode ──────────────────────────────────────────────────


class BencodeError(ValueError):
    pass


def _decode(data: bytes, i: int, spans: dict | None, path: tuple):
    if i >= len(data):
        raise BencodeError("unexpected end")
    c = data[i:i + 1]
    if c == b"i":
        j = data.index(b"e", i)
        try:
            return int(data[i + 1:j]), j + 1
        except ValueError:
            raise BencodeError("bad integer") from None
    if c == b"l":
        i += 1
        out = []
        while data[i:i + 1] != b"e":
            v, i = _decode(data, i, None, ())
            out.append(v)
        return out, i + 1
    if c == b"d":
        i += 1
        out = {}
        while data[i:i + 1] != b"e":
            k, i = _decode(data, i, None, ())
            if not isinstance(k, bytes):
                raise BencodeError("dictionary key is not a string")
            start = i
            v, i = _decode(data, i, spans if path == () else None, path + (k,))
            if spans is not None and path == () and k == b"info":
                spans["info"] = (start, i)
            out[k] = v
        return out, i + 1
    if c.isdigit():
        j = data.index(b":", i)
        n = int(data[i:j])
        if n < 0 or j + 1 + n > len(data):
            raise BencodeError("bad string length")
        return data[j + 1:j + 1 + n], j + 1 + n
    raise BencodeError(f"bad byte {c!r} at {i}")


def bdecode(data: bytes) -> tuple[object, tuple[int, int] | None]:
    """→ (value, (start, end) of the root "info" value or None)."""
    spans: dict = {}
    try:
        v, end = _decode(data, 0, spans, ())
    except (IndexError, ValueError) as e:
        raise BencodeError(str(e) or "not a .torrent") from None
    return v, spans.get("info")


def bencode(v) -> bytes:
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode("utf-8")
    if isinstance(v, (bytes, bytearray)):
        return b"%d:%s" % (len(v), bytes(v))
    if isinstance(v, (list, tuple)):
        return b"l" + b"".join(bencode(x) for x in v) + b"e"
    if isinstance(v, dict):
        out = [b"d"]
        for k in sorted(v):                         # keys sorted as raw bytes
            if isinstance(v[k], _Raw):
                out += [bencode(k), v[k].data]
            else:
                out += [bencode(k), bencode(v[k])]
        out.append(b"e")
        return b"".join(out)
    if isinstance(v, _Raw):
        return v.data
    raise TypeError(type(v))


class _Raw:
    """Already bencoded bytes, written as they are."""
    __slots__ = ("data",)

    def __init__(self, data: bytes):
        self.data = data


def text(b, encoding: str = "") -> str:
    if not isinstance(b, (bytes, bytearray)):
        return ""
    if encoding and encoding.lower().replace("-", "") not in ("utf8",):
        try:
            return bytes(b).decode(encoding)
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return bytes(b).decode("utf-8")
    except UnicodeDecodeError:
        return bytes(b).decode("cp1251", errors="replace")


# ── the model ────────────────────────────────────────────────
OK_SCHEMES = ("http://", "https://", "udp://", "wss://", "ws://")


def parse_trackers(s: str) -> list[list[str]]:
    """One URL per line; an empty line starts the next tier (as in qBittorrent)."""
    tiers: list[list[str]] = [[]]
    for line in s.splitlines():
        u = line.strip()
        if not u:
            if tiers[-1]:
                tiers.append([])
            continue
        if u not in (x for tier in tiers for x in tier):
            tiers[-1].append(u)
    return [tier for tier in tiers if tier]


def format_trackers(tiers: list[list[str]]) -> str:
    return "\n\n".join("\n".join(tier) for tier in tiers)


def bad_urls(urls: list[str], schemes=OK_SCHEMES) -> list[str]:
    return [u for u in urls if not u.lower().startswith(schemes) or " " in u]


class TorrentFile:
    """A .torrent opened for editing. Fields are plain Python values; save() / build() writes them back."""
    OUTER = (b"announce", b"announce-list", b"comment", b"comment.utf-8", b"created by", b"creation date",
             b"url-list")

    def __init__(self, data: bytes, path: str = ""):
        self.path = path
        self.original = data
        root, span = bdecode(data)
        if not isinstance(root, dict) or not isinstance(root.get(b"info"), dict) or span is None:
            raise BencodeError("there is no info dictionary — not a .torrent")
        self.root = root
        self.info: dict = root[b"info"]
        self.info_raw = data[span[0]:span[1]]
        self.encoding = text(root.get(b"encoding"))
        enc = self.encoding
        # outside info
        tiers: list[list[str]] = []
        al = root.get(b"announce-list")
        if isinstance(al, list):
            for tier in al:
                urls = [text(u, enc).strip() for u in tier] if isinstance(tier, list) else []
                urls = [u for u in urls if u]
                if urls:
                    tiers.append(urls)
        ann = text(root.get(b"announce"), enc).strip()
        if ann and not any(ann in tier for tier in tiers):
            tiers.insert(0, [ann])
        self.trackers = tiers
        ul = root.get(b"url-list")
        seeds = ul if isinstance(ul, list) else [ul] if isinstance(ul, bytes) else []
        self.webseeds = [text(u, enc).strip() for u in seeds if text(u, enc).strip()]
        self.comment = text(root.get(b"comment.utf-8")) or text(root.get(b"comment"), enc)
        self.created_by = text(root.get(b"created by"), enc)
        cd = root.get(b"creation date")
        self.creation_date: int | None = cd if isinstance(cd, int) and cd > 0 else None
        # inside info (changes the hash)
        self.name = text(self.info.get(b"name.utf-8")) or text(self.info.get(b"name"), enc)
        self.source = text(self.info.get(b"source"), enc)
        self.private = self.info.get(b"private") == 1
        self._orig_info = (self.name, self.source, self.private)

    # facts
    @property
    def v2(self) -> bool:
        return self.info.get(b"meta version") == 2

    @property
    def v1(self) -> bool:
        return b"pieces" in self.info

    @staticmethod
    def hashes(info_bytes: bytes, v1: bool, v2: bool) -> tuple[str, str]:
        return (hashlib.sha1(info_bytes).hexdigest() if v1 else "",
                hashlib.sha256(info_bytes).hexdigest() if v2 else "")

    def old_hashes(self) -> tuple[str, str]:
        return self.hashes(self.info_raw, self.v1, self.v2)

    def new_hashes(self) -> tuple[str, str]:
        return self.hashes(self._info_bytes(), self.v1, self.v2)

    def info_changed(self) -> bool:
        return (self.name, self.source, self.private) != self._orig_info

    def size_and_files(self) -> tuple[int, int]:
        files = self.info.get(b"files")
        if isinstance(files, list):
            real = [f for f in files if isinstance(f, dict) and b"p" not in (f.get(b"attr") or b"")]
            return sum(int(f.get(b"length", 0)) for f in real), len(real)
        if isinstance(self.info.get(b"length"), int):
            return int(self.info[b"length"]), 1
        tree = self.info.get(b"file tree")             # v2 only
        total = n = 0

        def walk(d):
            nonlocal total, n
            for k, v in d.items():
                if k == b"" and isinstance(v, dict):
                    total += int(v.get(b"length", 0))
                    n += 1
                elif isinstance(v, dict):
                    walk(v)
        if isinstance(tree, dict):
            walk(tree)
        return total, n

    def piece_length(self) -> int:
        return int(self.info.get(b"piece length", 0) or 0)

    # writing
    def _info_bytes(self) -> bytes:
        if not self.info_changed():
            return self.info_raw
        info = dict(self.info)
        name, source, private = self._orig_info
        if self.name != name:
            info[b"name"] = self.name.encode("utf-8")
            if b"name.utf-8" in info:
                info[b"name.utf-8"] = self.name.encode("utf-8")
        if self.source != source:
            if self.source:
                info[b"source"] = self.source.encode("utf-8")
            else:
                info.pop(b"source", None)
        if self.private != private:
            if self.private:
                info[b"private"] = 1
            else:
                info.pop(b"private", None)
        return bencode(info)

    def _out(self, s: str) -> bytes:
        """Text outside info in the file's own encoding (an old cp1251 torrent stays readable)."""
        enc = self.encoding
        if enc and enc.lower().replace("-", "") != "utf8":
            try:
                return s.encode(enc)
            except (LookupError, UnicodeEncodeError):
                pass
        return s.encode("utf-8")

    def build(self) -> bytes:
        root = {k: v for k, v in self.root.items() if k not in self.OUTER and k != b"info"}
        root[b"info"] = _Raw(self._info_bytes())
        urls = [u for tier in self.trackers for u in tier]
        if urls:
            root[b"announce"] = self._out(urls[0])
            if len(urls) > 1 or b"announce-list" in self.root:
                root[b"announce-list"] = [[self._out(u) for u in tier] for tier in self.trackers]
        if self.webseeds:
            root[b"url-list"] = [self._out(u) for u in self.webseeds]
        if self.comment:
            root[b"comment"] = self._out(self.comment)
            if b"comment.utf-8" in self.root:
                root[b"comment.utf-8"] = self.comment.encode("utf-8")
        if self.created_by:
            root[b"created by"] = self._out(self.created_by)
        if self.creation_date:
            root[b"creation date"] = int(self.creation_date)
        return bencode(root)

    def save(self, path: str | None = None) -> str:
        path = path or self.path
        data = self.build()
        TorrentFile(data)                               # what is written can be read back
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        self.path = path
        return path


def now() -> int:
    return int(time.time())


# ── the window ───────────────────────────────────────────────
def editor_dialog(parent, path: str = "", data: bytes | None = None, suggested: str = ""):
    """Open the editor for a file (or for bytes of a torrent in the client: then only «Save as…»)."""
    from .ui import TorrentEditorDialog
    d = TorrentEditorDialog(parent, path, data, suggested)
    d.show()
    return d


# ── replacing trackers in every .torrent of a folder ─────────
REPLACE_MODES = ("part", "full", "domain", "regex")


def folder_torrents(folder: str, recursive: bool = True) -> list[str]:
    out = []
    if recursive:
        for root, _dirs, files in os.walk(folder):
            out += [os.path.join(root, f) for f in files if f.lower().endswith(".torrent")]
    else:
        try:
            out = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".torrent")]
        except OSError:
            out = []
    return sorted(out, key=lambda p: p.lower())


def replace_url(url: str, find: str, repl: str, mode: str) -> str:
    """One tracker address after «find → replace» in the chosen mode (unchanged when nothing matches)."""
    import re
    from urllib.parse import urlsplit, urlunsplit
    if not find:
        return url
    if mode == "full":
        return repl if url.strip() == find.strip() else url
    if mode == "domain":
        u = urlsplit(url)
        host = u.hostname or ""
        f = find.lower().strip().strip(".")
        if host.lower() == f or host.lower().endswith("." + f):
            new_host = host[: len(host) - len(f)] + repl.strip() if host.lower() != f else repl.strip()
            netloc = u.netloc.replace(host, new_host, 1)
            return urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))
        return url
    if mode == "regex":
        try:
            return re.sub(find, repl, url)
        except re.error:
            return url
    return url.replace(find, repl)


def replace_tiers(tiers: list[list[str]], find: str, repl: str, mode: str) -> list[list[str]]:
    out = []
    for tier in tiers:
        new = []
        for u in tier:
            v = replace_url(u, find, repl, mode)
            if v and v not in new:
                new.append(v)
        if new:
            out.append(new)
    return out


def plan_folder(paths: list[str], find: str, repl: str, mode: str) -> list[dict]:
    """For every file: {"path", "tf" | "error", "old", "new", "hit"} — old / new are the flat URL lists."""
    out = []
    for p in paths:
        item = {"path": p, "tf": None, "error": "", "old": [], "new": [], "hit": False}
        try:
            with open(p, "rb") as f:
                tf = TorrentFile(f.read(), p)
        except Exception as e:                          # not a .torrent, damaged, unreadable
            item["error"] = str(e) or e.__class__.__name__
            out.append(item)
            continue
        item["tf"] = tf
        item["old"] = [u for tier in tf.trackers for u in tier]
        new_tiers = replace_tiers(tf.trackers, find, repl, mode)
        item["new"] = [u for tier in new_tiers for u in tier]
        item["new_tiers"] = new_tiers
        item["hit"] = new_tiers != tf.trackers
        out.append(item)
    return out


def apply_item(item: dict, backup: bool = True) -> str:
    """Write one planned file (a .torrent.bak copy first); → the path. The info hash does not change."""
    tf: TorrentFile = item["tf"]
    path = item["path"]
    if backup:
        bak = path + ".bak"
        if not os.path.exists(bak):
            with open(bak, "wb") as f:
                f.write(tf.original)
    tf.trackers = item["new_tiers"]
    return tf.save(path)
