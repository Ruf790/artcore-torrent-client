import re
from pathlib import Path

import artcore
from artcore import i18n

ROOT = Path(__file__).resolve().parent.parent


def test_version_is_the_same_everywhere():
    v = artcore.VERSION
    assert artcore.VERSION_TUPLE[:3] == tuple(int(x) for x in v.split("."))
    assert f'#define AppVersion   "{v}"' in (ROOT / "setup.iss").read_text(encoding="utf-8")
    info = (ROOT / "version_info.txt").read_text(encoding="utf-8")
    assert info.count(f"'{v}'") == 2 and info.count("(" + ", ".join(v.split(".")) + ", 0)") == 2


def test_every_text_has_both_languages():
    for key, pair in i18n.STRINGS.items():
        assert len(pair) == 2 and all(isinstance(s, str) for s in pair), key
        ph = [set(re.findall(r"\{\d\}", s)) for s in pair]
        assert ph[0] == ph[1], key


def test_texts_used_in_the_code_exist():
    missing = set()
    for f in (ROOT / "artcore").glob("*.py"):
        for key in re.findall(r"""\bt\(["']([a-z0-9_]+)["'][,)]""", f.read_text(encoding="utf-8")):
            if key not in i18n.STRINGS:
                missing.add((f.name, key))
    assert not missing


def test_peer_id_prefix_of_1_0_x():
    """Private trackers whitelist -Ag1000- : a 1.0.x release must not change it."""
    from artcore import engine
    src = Path(engine.__file__).read_text(encoding="utf-8")
    assert "Ag" in src and artcore.VERSION_TUPLE[:2] == (1, 0)
