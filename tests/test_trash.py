"""Removing a torrent together with its files: the Recycle Bin (1.0.65)."""
import os
import time

import pytest

from artcore import trash


def mk(root, *rels):
    for r in rels:
        p = root / r
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")


def names(root, paths):
    return sorted(os.path.relpath(p, root).replace(os.sep, "/") for p in paths)


def test_whole_folder_goes_as_one_item(tmp_path):
    mk(tmp_path, "A/1.flac", "A/cd2/2.flac")
    paths, prune, kept = trash.plan(str(tmp_path), ["A/1.flac", "A/cd2/2.flac"])
    assert names(tmp_path, paths) == ["A"] and prune == [] and kept == 0


def test_foreign_file_saves_the_folder(tmp_path):
    mk(tmp_path, "A/1.flac", "A/cd2/2.flac", "A/my-notes.txt")
    paths, prune, _ = trash.plan(str(tmp_path), ["A/1.flac", "A/cd2/2.flac"])
    assert names(tmp_path, paths) == ["A/1.flac", "A/cd2/2.flac"]
    assert names(tmp_path, prune) == ["A", "A/cd2"]
    assert trash.send(paths, prune, move=lambda p: os.remove(p) is None) == []
    assert (tmp_path / "A/my-notes.txt").exists() and not (tmp_path / "A/cd2").exists()


def test_files_of_another_torrent_are_kept(tmp_path):
    mk(tmp_path, "A/1.flac", "A/2.flac")
    keep = {trash._norm(str(tmp_path / "A/1.flac"))}
    paths, _, kept = trash.plan(str(tmp_path), ["A/1.flac", "A/2.flac"], keep)
    assert names(tmp_path, paths) == ["A/2.flac"] and kept == 1


@pytest.mark.parametrize("rel", ["../out.txt", "A/../../out.txt", "", ".", os.path.abspath("/out.txt")])
def test_never_outside_the_save_folder(tmp_path, rel):
    save = tmp_path / "save"
    save.mkdir()
    mk(tmp_path, "out.txt")
    assert trash.plan(str(save), [rel]) == ([], [], 0)


def test_missing_files_and_single_file(tmp_path):
    mk(tmp_path, "movie.mkv", "other.mkv")
    paths, prune, _ = trash.plan(str(tmp_path), ["movie.mkv", "gone.mkv"])
    assert names(tmp_path, paths) == ["movie.mkv"] and prune == []


def test_locked_file_is_retried_then_reported(tmp_path):
    mk(tmp_path, "a", "b")
    tries = []

    def move(p):
        tries.append(p)
        if p.endswith("b") or len(tries) < 3:
            return False
        os.remove(p)
        return True
    left = trash.send([str(tmp_path / "a"), str(tmp_path / "b")], wait=1.2, move=move)
    assert left == [str(tmp_path / "b")] and not (tmp_path / "a").exists()


def test_cancelled_when_the_torrent_is_back(tmp_path):
    mk(tmp_path, "a")
    trash.send([str(tmp_path / "a")], cancelled=lambda: True)
    assert (tmp_path / "a").exists()


def wait_job(engine, n=1):
    end = time.time() + 30
    while len(engine.trashed) < n and time.time() < end:
        time.sleep(0.05)
    assert len(engine.trashed) == n
    return engine.trashed


def test_engine_moves_the_data_to_the_real_bin(app, engine, make):
    tor, save = make("Album", {"1.flac": 40000, "cd2/2.flac": 9000})
    key = engine.add_torrent_file(tor, save)
    engine.remove(key, delete_files=True, to_trash=True)
    name, moved, left, kept = wait_job(engine)[0]
    assert (name, moved, left, kept) == ("Album", 1, [], 0)
    assert not os.path.exists(os.path.join(save, "Album"))
    assert engine.history[0]["deleted_files"] is True


def test_engine_keeps_files_of_a_cross_seed(app, engine, make):
    a, save = make("Album", {"1.flac": 40000, "2.flac": 9000})
    b, _ = make("Album", {"1.flac": 40000}, piece=32768)
    ka, kb = engine.add_torrent_file(a, save), engine.add_torrent_file(b, save)
    assert ka != kb
    engine.remove(ka, delete_files=True, to_trash=True)
    assert wait_job(engine)[0][3] == 1
    assert os.path.exists(os.path.join(save, "Album", "1.flac"))
    assert not os.path.exists(os.path.join(save, "Album", "2.flac"))
    engine.remove(kb, delete_files=True, to_trash=True)        # the last one takes the rest
    assert wait_job(engine, 2)[1][3] == 0
    assert not os.path.exists(os.path.join(save, "Album"))


def test_plain_removal_leaves_the_files(app, engine, make):
    tor, save = make("movie.mkv", 30000)
    engine.remove(engine.add_torrent_file(tor, save))
    time.sleep(0.3)
    assert os.path.exists(os.path.join(save, "movie.mkv")) and engine.trashed == []


def test_erase_for_good_still_works(app, engine, make):
    tor, save = make("movie.mkv", 30000)
    engine.remove(engine.add_torrent_file(tor, save), delete_files=True)
    end = time.time() + 15
    while os.path.exists(os.path.join(save, "movie.mkv")) and time.time() < end:
        time.sleep(0.1)
    assert not os.path.exists(os.path.join(save, "movie.mkv")) and engine.trashed == []
