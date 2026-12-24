"""Files without a torrent (1.0.66)."""
import os
import time

import pytest

from artcore import leftovers
from artcore.leftovers import Used, norm


def mk(root, *rels, size=10):
    for r in rels:
        p = root / r
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)


def found(root, used=None, folders=None):
    items = leftovers.scan(folders or [str(root)], used or Used())
    return sorted(os.path.relpath(i.path, root).replace(os.sep, "/") for i in items)


def test_free_folder_is_one_item_with_its_size(tmp_path):
    mk(tmp_path, "Old/1.flac", "Old/cd2/2.flac", "Old/Thumbs.db")
    i, = leftovers.scan([str(tmp_path)], Used())
    assert i.is_dir and i.size == 30 and i.files == 3 and i.path.endswith("Old")


def test_only_foreign_files_of_a_used_folder(tmp_path):
    mk(tmp_path, "A/1.flac", "A/notes.txt", "A/extra/x.jpg", "A/Thumbs.db")
    assert found(tmp_path, Used({norm(str(tmp_path / "A/1.flac"))})) == ["A/extra", "A/notes.txt"]


def test_taboo_folder_nested_root_and_same_root_twice(tmp_path):
    mk(tmp_path, "magnet/x.bin", "films/f.mkv", "z.bin")
    used = Used(folders={norm(str(tmp_path / "magnet"))})
    assert found(tmp_path, used, [str(tmp_path), str(tmp_path / "films"), str(tmp_path) + os.sep]) == ["films/f.mkv", "z.bin"]


@pytest.mark.skipif(os.name == "nt", reason="links need rights on Windows")
def test_links_are_not_followed_nor_offered(tmp_path):
    mk(tmp_path, "out/keep.txt", "dl/A/1.txt")
    os.symlink(tmp_path / "out", tmp_path / "dl/A/link")
    assert found(tmp_path / "dl") == ["A/1.txt"]


def test_drive_root_skips_system_folders(tmp_path, monkeypatch):
    mk(tmp_path, "Windows/a.dll", "$RECYCLE.BIN/b", "x.iso")
    monkeypatch.setattr(leftovers, "is_drive", lambda p: norm(p) == norm(str(tmp_path)))
    assert found(tmp_path) == ["x.iso"]


def test_checked_again_before_recycling(tmp_path):
    mk(tmp_path, "A/1.flac", "b.bin")
    a, one = str(tmp_path / "A"), str(tmp_path / "A/1.flac")
    assert leftovers.still_free(a, Used())
    assert not leftovers.still_free(a, Used({norm(one)}))
    assert not leftovers.still_free(one, Used(folders={norm(a)}))
    assert not leftovers.still_free(str(tmp_path / "gone"), Used())


def test_origin_from_history(tmp_path):
    h = [{"name": "Album", "save_path": str(tmp_path), "removed": 5}]
    assert leftovers.origin(str(tmp_path / "Album/cover.jpg"), h) is h[0]
    assert leftovers.origin(str(tmp_path / "Album 2"), h) is None


def test_engine_files_are_never_offered(engine, make, tmp_path):
    f, save = make("Album", {"a.flac": 40000, "cd2/b.flac": 20000})
    f2, _ = make("movie.mkv", 30000)
    key = engine.add_torrent_file(f, save)
    engine.add_torrent_file(f2, save)
    root = tmp_path / "save"
    mk(root, "Album/a.flac.!ac", f".{key}.parts", "Album/mine.txt", "old/x")
    assert found(root, engine.used_paths()) == ["Album/mine.txt", "old"]
    engine.remove(key, delete_files=False)
    assert "Album" in found(root, engine.used_paths())


def test_magnet_without_files_and_move_target(engine, make, tmp_path):
    root = tmp_path / "save"
    mk(root, "Some Name/x.bin")
    engine.add_magnet("magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=Some+Name", save_path=str(root))
    assert found(root, engine.used_paths()) == []
    f, save = make("Album", {"a.flac": 100})
    key = engine.add_torrent_file(f, save)
    mk(tmp_path, "new/Album/a.flac")
    engine._moves[key] = {"dest": str(tmp_path / "new"), "files": []}
    try:
        assert found(tmp_path / "new", engine.used_paths()) == []
    finally:
        engine._moves.pop(key)


def test_window_ticks_and_recycles(window, make, tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from artcore import trash
    from artcore.leftdlg import LeftoversDialog
    root = tmp_path / "dl"
    mk(root, "Old Album/a.flac", "big.iso", "keep.txt")
    w = window(save_path=str(root), categories=[], move_done_dir="")
    w.engine.history.append({"key": "0" * 40, "name": "Old Album", "save_path": str(root), "removed": time.time()})
    d = LeftoversDialog(w.engine, w.cfg, w)

    def wait():
        end = time.time() + 15
        while d.job is not None and time.time() < end:
            app.processEvents()
            time.sleep(.01)
        assert d.job is None
    d.scan()
    wait()
    assert len(d._all()) == 3 and d.chosen() == [] and not d.del_btn.isEnabled()
    d.old_btn.click()
    assert [os.path.basename(i.text(0)) for i in d.chosen()] == ["Old Album"]
    iso = next(i for i in d._all() if i.text(0).endswith("big.iso"))
    iso.setCheckState(0, Qt.Checked)
    d.find.setText("old")                       # hidden rows are not deleted
    sent, said = [], []
    monkeypatch.setattr(trash, "send", lambda paths, *a, **k: sent.extend(paths) or [])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: said.append(a[2]))
    d.recycle()
    wait()
    assert [os.path.basename(p) for p in sent] == ["Old Album"] and len(said) == 1 and len(d._all()) == 2
    d.reject()
