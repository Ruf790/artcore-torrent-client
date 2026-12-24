import os
import sys
import tempfile
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_home = tempfile.mkdtemp(prefix="artcore-test-")            # never the user's own settings
os.environ["APPDATA"] = os.environ["XDG_CONFIG_HOME"] = os.environ["XDG_DATA_HOME"] = _home
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import libtorrent as lt
import pytest


@pytest.fixture(autouse=True)
def slot_errors(monkeypatch):
    """Qt only prints an exception raised in a slot: make the test fail instead."""
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *e: seen.append(e))
    yield
    assert not seen, "".join(traceback.format_exception(*seen[0]))


@pytest.fixture(scope="session")
def app():
    from PySide6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    a.setStyle("Fusion")
    from artcore import theme
    theme.load_fonts()
    theme.apply(a, "light", "soft")
    return a


@pytest.fixture
def cfg():
    from artcore import config
    c = config.load()
    c.update(dht=False, lsd=False, upnp=False, port=0, check_updates=False, geoip=False, language="ru",
             theme="light", ui_style="soft", confirm_quit=False)
    return c


@pytest.fixture
def engine(tmp_path, cfg):
    from artcore.engine import Engine
    e = Engine(str(tmp_path / "data"), cfg)
    yield e
    e.shutdown()
    e.close(3.0)


@pytest.fixture
def make(tmp_path):
    """make("Album", {"a.flac": 100, "cd2/b.flac": 50}) → (.torrent path, save folder) with the data on disk;
    a plain number instead of the dict = a single-file torrent."""
    def go(name, files, save="save", piece=16384):
        root = tmp_path / save
        single = not isinstance(files, dict)
        items = {name: files} if single else {f"{name}/{k}": v for k, v in files.items()}
        fs = lt.file_storage()
        for i, (rel, size) in enumerate(items.items()):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(bytes([65 + i % 26]) * size)
            fs.add_file(rel, size)
        ct = lt.create_torrent(fs, piece, lt.create_torrent.v1_only)
        lt.set_piece_hashes(ct, str(root))
        out = tmp_path / f"{len(list(tmp_path.glob('*.torrent')))}-{name}.torrent"
        out.write_bytes(lt.bencode(ct.generate()))
        return str(out), str(root)
    return go


@pytest.fixture
def window(app, engine, cfg):
    from artcore import theme
    from artcore.i18n import set_lang
    from artcore.ui import MainWindow
    import shiboken6
    made = []

    def go(style="soft", width=1360, mode="light", **over):
        set_lang("ru")
        cfg.update(ui_style=style, theme=mode, **over)
        theme.apply(app, mode, style)
        w = MainWindow(engine, cfg)
        made.append(w)
        w.resize(width, 820)
        w.show()
        for _ in range(3):
            app.processEvents()
        return w
    yield go
    for w in made:
        w.timer.stop()
        w.tray.hide()
        w.hide()
        shiboken6.delete(w)              # deleteLater() waits for an event loop: windows would pile up
    app.processEvents()
