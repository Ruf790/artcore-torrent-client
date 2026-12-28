"""The Clean look (1.0.67)."""
import pytest
from PySide6.QtCore import Qt

from artcore import clean, theme, ui


def look(w, app, style, mode="light"):
    w.cfg["ui_style"] = style
    theme.apply(app, mode, style)
    w.retheme()
    for _ in range(3):
        app.processEvents()


def test_layout(window):
    w = window("clean", 1360)
    assert w.head_card.isHidden() and w.side_box.isVisible() and w.sidebar.parent() is w.side_box
    assert not any(k.isVisible() for k in w.kpis)
    assert w.split.orientation() == Qt.Horizontal and w.details_box.width() >= 330
    assert all(b.isVisible() for b in (*w._tb_icons, w.b_add, *w._clean_tools))


def test_details_move_under_the_list(window, app):
    w = window("clean", 1360)
    w.resize(1060, 820)
    app.processEvents()
    assert w.split.orientation() == Qt.Vertical and w.tab_more.isHidden()
    assert all(w.tabs.isTabVisible(i) for i in range(w.tabs.count()) if w.tabs.widget(i) is not w.details_page)
    w.resize(1360, 820)
    app.processEvents()
    assert w.split.orientation() == Qt.Horizontal and w.tab_more.isVisible()


def test_all_columns_fit(window, engine, make):
    engine.add_torrent_file(*make("movie.mkv", 30000))
    w = window("clean", 1360)
    hh = w.table.horizontalHeader()
    assert hh.length() <= w.table.viewport().width() and hh.sectionSize(ui.C_NAME) >= w.NAME_MIN


@pytest.mark.parametrize("other", ("soft", "vivid", "site", "fluent", "muted", "red", "material"))
def test_there_and_back(window, app, engine, make, other):
    """Another look gets its own columns, sidebar, header and tabs back, whatever the order."""
    engine.add_torrent_file(*make("movie.mkv", 30000))
    w = window(other, 1360)
    hh = w.table.horizontalHeader()

    def state():
        return (w.split.orientation(), w.head_card.isHidden(), w.sidebar.isHidden(), w.sidebar.parent(),
                [hh.isSectionHidden(c) for c in range(len(ui.COLS))], hh.isHidden(),
                [w.tabs.isTabVisible(i) for i in range(w.tabs.count())], w.tab_more.isHidden(),
                [w.files_tbl.isColumnHidden(c) for c in range(4)], w.table.verticalHeader().defaultSectionSize(),
                [b.isHidden() for b in (w.b_new, w.det_btn, w.fs_btn, w.sort_btn, w.more_btn, *w._clean_tools)],
                [k.isHidden() for k in w.kpis], w.update_pill.parent() is w.head_card, w.search.placeholderText(),
                [b.text() for b in w._tb_text if b.isVisible()])
    before = state()
    look(w, app, "clean")
    assert w._clean_on and state() != before
    look(w, app, "clean", "dark")
    w.tick()
    look(w, app, other)
    w.tick()
    assert state() == before


def test_own_columns_are_remembered(window, app, engine, cfg):
    w = window("clean", 1360)
    hh = w.table.horizontalHeader()
    hh.setSectionHidden(ui.C_SEEDS, False)
    w.save_ui_state()
    w2 = window("clean", 1360)
    assert not w2.table.isColumnHidden(ui.C_SEEDS) and w2.table.isColumnHidden(ui.C_PROG)
    look(w2, app, "soft")
    assert not w2.table.isColumnHidden(ui.C_PROG) and not w2.table.isColumnHidden(ui.C_QUEUE)


def test_details_width_is_remembered(window, app):
    w = window("clean", 1360)
    w.split.setSizes([700, 440])
    want = w.split.sizes()
    w.save_ui_state()
    assert abs(window("clean", 1360).split.sizes()[1] - want[1]) <= 12


def test_extra_pages(window, engine, make):
    engine.add_torrent_file(*make("movie.mkv", 30000))
    w = window("clean", 1360)
    w.table.selectRow(0)
    log = w.tabs.indexOf(w.log)
    assert not w.tabs.isTabVisible(log)
    menu = w.tab_more.menu()
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == w.tabs.tabText(log)).trigger()
    assert w.tabs.currentWidget() is w.log and w.tabs.isTabVisible(log)
    w.tabs.setCurrentWidget(w.summary_page)
    assert not w.tabs.isTabVisible(log) and w.tabs.isTabVisible(w.tabs.indexOf(w.peers_page))


def test_warnings_without_the_header(window, engine, monkeypatch):
    w = window("clean", 1360, alt_on=True)
    w.tick()
    assert ui.t("meta_alt") in w.sb_note.text() and ui.VERSION not in w.sb_note.text()
    monkeypatch.setattr(engine, "bind_ok", False)
    w.cfg["bind_interface"] = "wg0"
    w.tick()
    assert "wg0" in w.sb_note.text()


def test_menu_strip_and_sidebar(window, app):
    w = window("clean", 1360)
    w.cl_more.menu().aboutToShow.emit()
    acts = {a.text().split("\t")[0]: a for a in w.cl_more.menu().actions()}
    acts[ui.t("cl_strip")].trigger()
    assert w.speed_strip.isVisible() and w.cfg["clean_strip"]
    w.set_sidebar(False)
    app.processEvents()
    assert w.side_box.isHidden() and w.pill_bar.isVisible()
    w.set_details(False)
    assert w.details_box.isHidden()


def test_update_button_stays_reachable(window, app):
    w = window("clean", 1360)
    assert w.update_pill.isHidden()
    w.update_pill.setText("1.0.99")
    w.update_pill.show()
    app.processEvents()
    assert w.update_pill.isVisible()
    look(w, app, "clean", "dark")
    assert w.update_pill.isVisible() and w.power_pill.isHidden()


def test_compact_rows(window):
    w = window("clean", 1360)
    w.set_compact(True)
    assert w.table.verticalHeader().defaultSectionSize() == clean.ROW_COMPACT
    w.set_compact(False)
    assert w.table.verticalHeader().defaultSectionSize() == clean.ROW


def test_short_numbers():
    assert [clean.short(n) for n in (0, 512, 1536, 717 * 1024**2, 14.2 * 1024**3, 1023.9 * 1024**2)] == \
        ["0 B", "512 B", "1.5 KB", "717 MB", "14.2 GB", "1.0 GB"]
    assert clean.speed(0) == "" and clean.speed(640 * 1024) == "640 KB/s"


@pytest.mark.parametrize("mode", ("light", "dark"))
def test_toolbar_icons_are_visible_in_vivid(window, mode):
    """White icons on the light buttons by the search field could not be seen."""
    window("vivid", 1360, mode)
    assert theme.current["tool_ic"].lower() != "#ffffff"
