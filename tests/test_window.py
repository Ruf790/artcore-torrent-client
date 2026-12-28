"""The main window: nothing cut off, whatever the look and the width (1.0.65)."""
import pytest
from PySide6.QtWidgets import QPushButton

from artcore import theme, ui

LOOKS = ("clean", "site", "soft", "vivid", "muted", "fluent", "red")


@pytest.mark.parametrize("style", LOOKS)
def test_toolbar_is_never_squeezed(window, app, style):
    w = window(style, 1060)
    for width in (1060, 1200, 1360, 1920, 1100):
        w.resize(width, 820)
        app.processEvents()
        lay, right = w._actions_lay, 0
        for i in range(lay.count()):
            b = lay.itemAt(i).widget()
            if b is None or not b.isVisible():
                continue
            assert b.x() >= right, f"{width}: {b.objectName()} overlaps its neighbour"
            right = b.x() + b.width()
            if isinstance(b, QPushButton):
                assert b.width() >= b.sizeHint().width(), f"{width}: {b.text()}"
        assert right <= w.centralWidget().width()


def test_buttons_get_their_text_back(window, app):
    w = window(width=1060)
    assert w.q_up.text() == "" and w.q_up.toolTip()
    w.resize(1920, 820)
    app.processEvents()
    assert all(b.text() == text for b, text in w._tb_text.items())


@pytest.mark.parametrize("width", (1060, 1360, 1920))
def test_name_column_stays_readable(window, app, engine, make, width):
    engine.add_torrent_file(*make("movie.mkv", 30000))       # an empty list shows a placeholder instead of the table
    w = window(width=width)
    hh = w.table.horizontalHeader()
    assert hh.sectionSize(ui.C_NAME) >= w.NAME_MIN
    if width == 1920:                       # room for everything: no sideways scrolling
        assert hh.length() <= w.table.viewport().width()


def test_name_column_after_showing_more_columns(window, app):
    w = window(width=1360)
    hh = w.table.horizontalHeader()
    for c in ui.HIDDEN_COLS:
        hh.setSectionHidden(c, False)
    assert hh.sectionSize(ui.C_NAME) >= w.NAME_MIN


def test_details_panel_toggle(window, cfg):
    w = window()
    before = w.list_stack.height()
    w.set_details(False)
    ui.QApplication.processEvents()
    assert w.details_box.isHidden() and cfg["details_panel"] is False and w.list_stack.height() > before + 100
    w.tick()
    w.set_details(True)
    assert w.details_box.isVisible() and w.det_btn.isChecked()


def test_details_come_back_in_material(window, app):
    w = window(details_panel=False)
    assert w.details_box.isHidden()
    theme.apply(app, "light", "material")
    w.retheme()
    assert not w.details_box.isHidden()


def test_tile_modes(window):
    line = window(kpi_mode="line").k_down.height()
    big = window(kpi_mode="big").k_down.height()
    assert line < big - 15
    assert not window(kpi_mode="off").k_down.isVisible()


def test_settings_keep_the_new_options(window, app, cfg):
    w = window(kpi_mode="big", delete_to_trash=False)
    d = ui.SettingsDialog(cfg, w)
    got = d.result_cfg(side_effects=False)
    assert got["kpi_mode"] == "big" and got["delete_to_trash"] is False
    d.kpi_mode.setCurrentIndex(d.kpi_mode.findData("off"))
    d.to_trash.setChecked(True)
    got = d.result_cfg(side_effects=False)
    assert got["kpi_mode"] == "off" and got["delete_to_trash"] is True


@pytest.mark.parametrize("to_trash, expect", ((True, (True, True)), (False, (True, False))))
def test_remove_dialog(window, engine, make, monkeypatch, to_trash, expect):
    from artcore import swal
    tor, save = make("movie.mkv", 30000)
    key = engine.add_torrent_file(tor, save)
    w = window(delete_to_trash=to_trash)
    w.tick()
    monkeypatch.setattr(w, "selected_keys", lambda: [key])
    monkeypatch.setattr(swal.Swal, "exec", lambda self: 0)
    calls = []
    monkeypatch.setattr(engine, "remove", lambda k, delete_files=False, to_trash=False: calls.append((delete_files, to_trash)))
    w.remove_selected(with_files=True)
    w.remove_selected()
    assert calls == [expect, (False, False)]


def test_failed_recycling_is_reported(window, engine):
    w = window()
    said = []
    w.toast = lambda *a, **k: said.append(a)
    engine.trashed.append(("Film", 0, ["D:/Film"], 0))
    w.tick()
    assert said and said[0][0] == "error" and engine.trashed == []
