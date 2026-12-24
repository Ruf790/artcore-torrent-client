"""Rules for new torrents (1.0.66)."""
import pytest

from artcore import rules


@pytest.mark.parametrize("mask,name,ok", [
    ("2160p remux", "Dune.Part.Two.2024.2160p.UHD.BluRay.Remux.HEVC", True),
    ("2160p remux", "Dune.2024.2160p.WEB-DL", False),
    ("flac | ape", "Artist - Album (1993) [FLAC]", True),
    ("flac | ape", "Artist - Album [MP3]", False),
    ("1080p -cam", "Film.1080p.CAM", False),
    ("1080p -cam", "Film.1080p.BluRay", True),
    ("s0*e*", "Show.S02E05.720p", True),
    ("дюна", "Дюна: Часть вторая", True),
    ("web-dl", "Film.2024.WEB-DL.1080p", True),
    ("web-dl", "Film.2024.WEB.DL.1080p", True),
])
def test_names(mask, name, ok):
    assert rules.name_ok(mask, name) is ok


def test_both_conditions_order_and_off():
    rs = [{"on": False, "name": "flac", "category": "off"}, {"name": "", "tracker": "", "category": "empty"},
          {"name": "flac", "tracker": "music.org", "category": "both"}, {"tracker": "films", "category": "films"}]
    assert rules.pick(rs, "A [FLAC]", ["tr.music.org"])["category"] == "both"
    assert rules.pick(rs, "A [FLAC]", ["films.net"])["category"] == "films"
    assert rules.pick(rs, "A [FLAC]", ["other.net"]) is None


def test_hosts():
    assert rules.hosts_of(["http://www.a.org:80/ann", "udp://a.org/x", "http://[bad", ""]) == ["a.org"]


def setup_rules(cfg, tmp_path):
    cfg.update(show_add_dialog=False, categories=[{"name": "Music", "path": str(tmp_path / "music")}],
               save_path=str(tmp_path / "save"),
               add_rules=[{"name": "album", "category": "Music", "tags": ["new"]},
                          {"name": "film", "category": "Gone", "path": str(tmp_path / "films")}])


def test_silent_adding(window, engine, make, cfg, tmp_path):
    setup_rules(cfg, tmp_path)
    w = window()
    w.add_item(make("Album", {"a.flac": 100}, save="src")[0])
    w.add_item(make("Film.mkv", 100, save="src")[0])
    w.add_item(make("Other", {"o.bin": 100}, save="src")[0])
    by = {h.status().name: (k, h.status().save_path) for k, h in engine.handles.items()}
    k, path = by["Album"]
    assert path.endswith("music") and engine.opts[k]["category"] == "Music" and engine.opts[k]["tags"] == ["new"]
    k, path = by["Film.mkv"]                       # its category was deleted: the folder only
    assert path.endswith("films") and not engine.opts.get(k, {}).get("category")
    assert by["Other"][1].endswith("save")


def test_watch_folder(engine, make, cfg, tmp_path):
    import os
    import shutil
    setup_rules(cfg, tmp_path)
    watch = tmp_path / "watch"
    watch.mkdir()
    f = shutil.copy(make("Album", {"a.flac": 100}, save="src")[0], watch)
    os.utime(f, (1, 1))
    cfg.update(watch_dir=str(watch), watch_category="")
    assert len(engine.scan_watch_dir()) == 1
    (k, h), = engine.handles.items()
    assert h.status().save_path.endswith("music") and engine.opts[k]["category"] == "Music"


@pytest.mark.parametrize("style", ["soft", "material"])
def test_add_window_is_filled_in(window, engine, make, cfg, tmp_path, style):
    import libtorrent as lt
    from artcore.ui import AddTorrentDialog
    setup_rules(cfg, tmp_path)
    w = window(style)
    ti = lt.torrent_info(make("Album", {"a.flac": 100}, save="src")[0])
    r = engine.rule_for("Album", [])
    d = AddTorrentDialog(cfg, ti.name(), ti, w, rule=r, rule_path=engine.rule_path(r))
    assert d.cat.currentData() == "Music" and d.path.text().endswith("music")
    r = engine.rule_for("Film", [])
    d = AddTorrentDialog(cfg, "Film", None, w, rule=r, rule_path=engine.rule_path(r))
    assert d.cat.currentData() == "" and d.path.text().endswith("films")


def test_batch(app, window, engine, make, cfg, tmp_path):
    from artcore.panels import BatchAddDialog
    setup_rules(cfg, tmp_path)
    w = window()
    items = [make("Album", {"a.flac": 100}, save="src")[0], make("Other", {"o.bin": 100}, save="src")[0]]
    d = BatchAddDialog(cfg, items, set(), [], w, engine)
    a, o = d.selected()
    assert d.folder_for(a).endswith("music") and d.folder_for(o).endswith("save")
    d.rules_cb.setChecked(False)
    assert d.folder_for(a) == d.folder_for(o) and d.rule_of(a) is None


def test_editor_round_trip(app):
    from artcore.dialogs import AddRulesEditor
    rs = [{"on": True, "name": "flac", "tracker": "", "category": "Music", "path": "", "tags": ["a", "b"]},
          {"on": False, "name": "", "tracker": "x.org", "category": "", "path": "D:/x", "tags": []}]
    e = AddRulesEditor(rs, lambda: ["Music"])
    assert e.rules() == rs
    e.tbl.selectRow(1)
    e._move(-1)
    assert e.rules() == rs[::-1]
    e._new()                                      # an empty row is not kept
    assert len(e.rules()) == 2
