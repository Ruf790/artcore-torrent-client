"""NFO, text and picture preview (1.0.66)."""
import pytest

from artcore import viewer


@pytest.mark.parametrize("name,raw,text", [
    ("a.nfo", "▄▄██ RELEASE ██▄▄\r\n░░▒▒".encode("cp437"), "▄▄██ RELEASE ██▄▄\n░░▒▒"),
    ("a.nfo", "Привет, это описание релиза".encode("cp1251"), "Привет, это описание релиза"),
    ("a.txt", "Привет".encode("utf-8-sig"), "Привет"),
    ("a.txt", "Привет".encode("utf-16"), "Привет"),
    ("a.log", "Трек 1".encode("cp1251"), "Трек 1"),
])
def test_encodings(tmp_path, name, raw, text):
    p = tmp_path / name
    p.write_bytes(raw)
    assert viewer.read_text(str(p)) == text


def test_long_text_cut_inside_a_letter(tmp_path, monkeypatch):
    monkeypatch.setattr(viewer, "TEXT_MAX", 5)
    p = tmp_path / "a.txt"
    p.write_bytes("Привет".encode())
    assert viewer.read_text(str(p)) == "Пр"


def test_dialog(app, tmp_path):
    from PySide6.QtGui import QImage
    from artcore.i18n import set_lang
    set_lang("ru")
    img = QImage(300, 200, QImage.Format_RGB32)
    img.fill(0)
    img.save(str(tmp_path / "cover.png"))
    (tmp_path / "a.nfo").write_text("hello")
    (tmp_path / "bad.jpg").write_text("no picture")
    d = viewer.ViewerDialog([(n, str(tmp_path / n)) for n in ("a.nfo", "cover.png", "bad.jpg", "gone.txt")])
    assert d.text.toPlainText() == "hello" and not d.prev.isEnabled()
    d.go(1)
    assert d.stack.currentWidget() is d.scroll and "300×200" in d.info.text()
    for _ in range(2):
        d.go(1)
        assert d.stack.currentWidget() is d.text and d.text.toPlainText()
    d.go(1)
    assert d.i == 3


def test_only_finished_files(window, engine, make):
    import time
    f, save = make("Album", {"a.flac": 40000, "info.nfo": 100})
    key = engine.add_torrent_file(f, save)
    w = window()
    end = time.time() + 15
    while time.time() < end and any(x["progress"] < 1 for x in engine.files(key)):
        time.sleep(.05)
    idx = {x["path"].split("/")[-1].split("\\")[-1]: x["index"] for x in engine.files(key)}
    assert w.can_view_file(key, idx["info.nfo"]) and not w.can_view_file(key, idx["a.flac"])
