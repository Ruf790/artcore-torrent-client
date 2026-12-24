"""Rules for new torrents (1.0.66): words in the name and / or the tracker → category, folder, tags.
Rules are checked from top to bottom, the first one that fits is used."""
from __future__ import annotations

import re
from urllib.parse import urlsplit


def _plain(s: str) -> str:
    """Release names use . _ - between words: "Dune.Part_Two" is found by "dune part two"."""
    return re.sub(r"[\s._\-]+", " ", (s or "").casefold()).strip()


def hosts_of(urls) -> list[str]:
    out = []
    for u in urls:
        try:
            h = (urlsplit(u).hostname or "").lower().removeprefix("www.")
        except ValueError:
            continue
        if h and h not in out:
            out.append(h)
    return out


def _has(name: str, word: str) -> bool:
    w = _plain(word)
    if "*" in w:
        return re.search(".*".join(re.escape(p) for p in w.split("*")), name) is not None
    return bool(w) and w in name


def name_ok(mask: str, name: str) -> bool:
    """"2160p remux" — all words; "flac | ape" — either side; "-cam" — must not be there."""
    plain = _plain(name)
    for side in mask.split("|"):
        words = side.split()
        if not words:
            continue
        if all(not _has(plain, w[1:]) if w.startswith("-") and len(w) > 1 else _has(plain, w) for w in words):
            return True
    return not mask.strip(" |")


def matches(rule: dict, name: str, hosts: list[str]) -> bool:
    mask, tracker = (rule.get("name") or "").strip(), (rule.get("tracker") or "").strip().lower()
    if not rule.get("on", True) or not (mask or tracker):       # a rule without a condition fits nothing
        return False
    if tracker and not any(tracker in h for h in hosts):
        return False
    return not mask or name_ok(mask, name)


def pick(rules: list[dict], name: str, hosts: list[str]) -> dict | None:
    return next((r for r in rules or [] if matches(r, name, hosts)), None)


def title(rule: dict) -> str:
    return " · ".join(x for x in ((rule.get("name") or "").strip(), (rule.get("tracker") or "").strip()) if x)
