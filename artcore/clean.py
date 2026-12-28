# SPDX-License-Identifier: LGPL-3.0-or-later
"""The «Clean» look (1.0.67): one row of buttons, the filters as a full-height column on the left, the progress
line right under the name, the details beside the list (below it in a narrow window). Colours: theme.CLEAN.

CleanMixin is a part of ui.MainWindow; ui is imported inside the functions because ui imports this module."""
from __future__ import annotations

import qtawesome as qta
from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QActionGroup, QColor, QFont, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMenu, QScrollArea,
                               QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget)

from . import APP_TITLE, theme, widgets
from .i18n import t

C = theme.current
ROW, ROW_COMPACT = 56, 38          # list row heights


def is_on() -> bool:
    return theme.current_style == "clean"


def short(n: float) -> str:
    """Sizes in the list: three digits are enough (14.2 GB, 717 MB)."""
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        n /= 1024
        if n < 999.5 or unit == "PB":
            return f"{n:.0f} {unit}" if n >= 99.95 else f"{n:.1f} {unit}"


def speed(n: int) -> str:
    return short(n) + "/s" if n > 0 else ""


def _soft(key: str, alpha: int = 38) -> QColor:
    c = QColor(C.get(key, key))
    c.setAlpha(alpha)
    return c


class NameDelegate(QStyledItemDelegate):
    """Name column: a tinted tile with the content type, the name, the progress line and the percentage."""
    BAR = {"seeding": "success", "finished": "success", "paused": "warning", "stopped": "secondary",
           "queued": "secondary", "error": "danger", "missing": "danger", "checking": "warning",
           "metadata": "warning", "moving": "info"}

    def paint(self, painter, option, index):
        from . import ui
        r = ui._row_of(index)
        rect = option.rect
        small = rect.height() < 50
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        ui._paint_cell_bg(painter, option)
        side = 26 if small else 34
        tile = QRectF(rect.left() + 10, rect.center().y() - side / 2 + 0.5, side, side)
        name, col = widgets._TORRENT_ICON.get(r.kind, widgets._TORRENT_ICON["file"])
        painter.setPen(Qt.NoPen)
        painter.setBrush(_soft(col))
        painter.drawRoundedRect(tile, 7 if small else 9, 7 if small else 9)
        px = 13 if small else 16
        painter.drawPixmap(int(tile.center().x() - px / 2), int(tile.center().y() - px / 2),
                           qta.icon(name, color=C.get(col, col)).pixmap(px, px))
        left = tile.right() + 11
        width = rect.right() - left - 8
        f = QFont(option.font)
        f.setPointSizeF(9.5 if small else 10)
        f.setWeight(QFont.DemiBold)
        painter.setFont(f)
        painter.setPen(QColor(C["emphasis"]))
        top = rect.top() + (4 if small else 9)
        painter.drawText(QRectF(left, top, width, 20), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(f).elidedText(r.name, Qt.ElideMiddle, int(width)))
        f = QFont(option.font)
        f.setPointSizeF(8 if small else 8.5)
        painter.setFont(f)
        pw = QFontMetrics(f).horizontalAdvance("100.0%") + 2
        p = max(0.0, min(1.0, r.progress))
        y = rect.bottom() - (10 if small else 18)
        bar = QRectF(left, y - 2, max(20.0, width - pw - 6), 4 if small else 5)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["track"]))
        painter.drawRoundedRect(bar, bar.height() / 2, bar.height() / 2)
        if p > 0:
            key = self.BAR.get(ui._bar_state(r), "primary")
            painter.setBrush(QColor(C[key]))
            painter.drawRoundedRect(QRectF(bar.left(), bar.top(), max(bar.height(), bar.width() * p), bar.height()),
                                    bar.height() / 2, bar.height() / 2)
        painter.setPen(QColor(C["secondary"]))
        painter.drawText(QRectF(bar.right() + 4, bar.center().y() - 9, pw + 2, 18), Qt.AlignRight | Qt.AlignVCenter,
                         "100%" if p >= 1 else f"{p * 100:.1f}%")
        painter.restore()


STATE_TEXT = {"downloading": "primary_text", "metadata": "warning_text", "checking": "warning_text",
              "seeding": "success_text", "finished": "success_text", "paused": "warning_text",
              "stopped": "secondary", "queued": "secondary", "moving": "info_text",
              "error": "danger_text", "tracker_error": "danger_text", "missing": "danger_text"}


def paint_state(painter, option, r) -> None:
    """Status column: coloured words, no pill; a shield while the tracker is still owed seeding time."""
    from . import ui
    painter.save()
    ui._paint_cell_bg(painter, option)
    f = QFont(option.font)
    f.setPointSizeF(9)
    f.setWeight(QFont.DemiBold)
    painter.setFont(f)
    painter.setPen(QColor(C[STATE_TEXT.get(r.state, "secondary")]))
    box = QRectF(option.rect).adjusted(6, 0, -(22 if r.hnr else 4), 0)
    fm = QFontMetrics(f)
    text = fm.elidedText(ui.state_text(r), Qt.ElideRight, int(box.width()))
    painter.drawText(box, Qt.AlignLeft | Qt.AlignVCenter, text)
    if r.hnr:
        painter.drawPixmap(int(box.left() + fm.horizontalAdvance(text) + 6), int(box.center().y() - 6),
                           qta.icon("fa6s.shield-halved", color=C["warning"]).pixmap(12, 12))
    painter.restore()


def paint_side_row(painter, option, index, sub: str, small: QFont) -> None:
    """A row of the filter column: rounded highlight over both cells, icon, label, count on the right."""
    from .panels import ROLE_ICON
    first = index.column() == 0
    head = not index.parent().isValid()
    r = QRectF(option.rect)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    font = index.data(Qt.FontRole)
    on = isinstance(font, QFont) and font.weight() >= QFont.DemiBold and not head
    hover = bool(option.state & QStyle.State_MouseOver) and not head
    if on or hover:                        # the round corners belong to the whole row, not to a cell
        painter.setClipRect(r)
        whole = QRectF(r.left() - (0 if first else 40), r.top() + 1, r.width() + 40, r.height() - 2)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["selection" if on else "secondary_bg"]))
        painter.drawRoundedRect(whole, 8, 8)
    f = QFont(option.font)
    f.setPointSizeF(8.5 if head or not first else 9.5)
    f.setWeight(QFont.DemiBold if on or head else QFont.Normal)
    painter.setFont(f)
    line = QRectF(r.left(), r.top() + (3 if sub else 0), r.width(), r.height() - (3 + QFontMetrics(small).height() if sub else 0))
    text = str(index.data() or "")
    if not first:
        painter.setPen(QColor(C["primary_text" if on else "secondary"]))
        painter.drawText(line.adjusted(0, 0, -8, 0), Qt.AlignRight | Qt.AlignVCenter, text)
        painter.restore()
        return
    x = line.left() + 8
    ic = index.data(ROLE_ICON)
    if ic and not head:
        col = "primary" if on else "danger" if ic[1] == "danger" else "secondary"
        painter.drawPixmap(int(x), int(line.center().y() - 7), widgets.icon(ic[0], col).pixmap(14, 14))
        x += 24
    painter.setPen(QColor(C["secondary" if head else "emphasis" if on else "body"]))
    if head:
        line.adjust(0, 8, 0, 0)
    painter.drawText(QRectF(x, line.top(), line.right() - x, line.height()), Qt.AlignLeft | Qt.AlignVCenter,
                     QFontMetrics(f).elidedText(text, Qt.ElideRight, int(line.right() - x)))
    if sub:
        painter.setFont(small)
        painter.setPen(QColor(C["secondary"]))
        w = option.widget.viewport().width() - x - 8 if option.widget else r.width()
        painter.setClipping(False)
        painter.drawText(QRectF(x, line.bottom() - 2, w, QFontMetrics(small).height()), Qt.AlignLeft | Qt.AlignTop,
                         QFontMetrics(small).elidedText(sub, Qt.ElideRight, int(w)))
    painter.restore()


class SpeedStrip(QFrame):
    """The optional strip over the list: both speeds in large digits and the graph of the whole client."""
    def __init__(self):
        from .ui import SpeedGraph
        super().__init__()
        self.setObjectName("speedStrip")
        self.setFixedHeight(92)
        h = QHBoxLayout(self)
        h.setContentsMargins(18, 10, 14, 10)
        h.setSpacing(26)
        self.vals = []
        for name, cap in (("stripDown", "kpi_down"), ("stripUp", "kpi_up")):
            col = QVBoxLayout()
            col.setSpacing(0)
            v = QLabel("—")
            v.setObjectName(name)
            v.setMinimumWidth(130)
            lab = QLabel(t(cap))
            lab.setObjectName("meta")
            col.addStretch()
            col.addWidget(v)
            col.addWidget(lab)
            col.addStretch()
            h.addLayout(col)
            self.vals.append(v)
        self.graph = SpeedGraph(compact=True)
        h.addWidget(self.graph, 1)

    def show_speed(self, hist, down: int, up: int) -> None:
        from .ui import fmt_size
        self.vals[0].setText(f"↓ {fmt_size(down)}/s")
        self.vals[1].setText(f"↑ {fmt_size(up)}/s")
        self.graph.set_series(*hist)


class CleanMixin:
    DETAILS_BESIDE = 1110          # the details go under the list when the part right of the filters is narrower
    _clean_on = False
    _clean_side = None             # details beside the list: True / False, None = not laid out yet
    _clean_table_saved = None      # the column layout of the other looks
    _clean_table = None            # the column layout of this one
    _clean_split: dict = {}

    # ── parts that exist from the start and stay hidden in the other looks ──────
    def _build_clean_side(self) -> QFrame:
        self.side_box = box = QFrame()
        box.setObjectName("cleanSide")
        v = QVBoxLayout(box)
        v.setContentsMargins(8, 13, 4, 6)
        v.setSpacing(8)
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(10)
        logo = QLabel()
        logo.setObjectName("cleanLogo")
        logo.setFixedSize(32, 32)
        logo.setAlignment(Qt.AlignCenter)
        self._themed_icon(lambda _ic: logo.setPixmap(qta.icon("fa6s.cloud-arrow-down", color="#ffffff").pixmap(17, 17)),
                          "fa6s.cloud-arrow-down")
        name = QLabel(APP_TITLE)
        name.setObjectName("cleanTitle")
        row.addWidget(logo)
        row.addWidget(name, 1)
        v.addLayout(row)
        self._side_lay = v
        box.hide()
        return box

    def _build_clean_tools(self, lay) -> None:
        def tool(name, tip, slot=None):
            b = QToolButton()
            b.setObjectName("iconBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.setIconSize(QSize(15, 15))
            b.setToolTip(tip)
            if slot:
                b.clicked.connect(slot)
            self._themed_icon(b.setIcon, name, "tool_ic")
            b.hide()
            lay.addWidget(b)
            return b
        self.cl_stats = tool("fa6s.chart-column", t("sw_open"), self.stats_window)
        self.cl_theme = tool("fa6s.circle-half-stroke", t("theme_toggle"), self.toggle_theme)
        self.cl_gear = tool("fa6s.gear", t("settings") + " (Ctrl+,)", lambda: self.settings_dialog())
        self.cl_more = tool("fa6s.ellipsis", t("cl_more"))
        self.cl_more.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self.cl_more)
        m.aboutToShow.connect(self._fill_clean_menu)
        self.cl_more.setMenu(m)
        self._clean_tools = (self.cl_stats, self.cl_theme, self.cl_gear, self.cl_more)

    def _fill_clean_menu(self) -> None:
        """Everything the header and the toolbar of the other looks have; filled on every opening (ticks, colours)."""
        from .ui import ProgressDelegate, icon
        m = self.cl_more.menu()
        m.clear()

        def tick(text, on, slot):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(on)
            a.triggered.connect(slot)
        tick(t("cl_filters") + "\tCtrl+B", not self.sidebar.isHidden(), self.set_sidebar)
        tick(t("cl_details") + "\tF4", not self.details_box.isHidden(), self.set_details)
        tick(t("compact_menu") + "\tCtrl+Shift+L", ProgressDelegate.compact, self.set_compact)
        tick(t("cl_strip"), bool(self.cfg.get("clean_strip")), self.set_clean_strip)
        m.addSeparator()
        m.addAction(icon("fa6s.file-circle-plus", "ic_create"), t("create_torrent") + "\tCtrl+N", self.create_torrent_dialog)
        m.addAction(icon("fa6s.file-pen", "info"), t("te_title") + "\tCtrl+Shift+T", lambda: self.torrent_editor())
        m.addAction(icon("fa6s.folder-tree", "info"), t("ft_title") + "\tCtrl+Shift+R", lambda: self.folder_trackers())
        m.addAction(icon("fa6s.rss", "orange"), t("rss_title"), self.rss_dialog)
        m.addSeparator()
        m.addAction(icon("fa6s.file-circle-question"), t("fs_title") + "\tF3", self.file_search)
        m.addAction(icon("fa6s.broom", "orange"), t("lo_title") + "\tCtrl+Shift+D", self.leftovers_dialog)
        m.addAction(icon("fa6s.clock-rotate-left"), t("cl_history") + "\tCtrl+H", self.history_dialog)
        m.addAction(icon("fa6s.file-excel", "success"), t("xl_menu") + "\tCtrl+Shift+E", self.export_list)
        m.addAction(icon("fa6s.file-import"), t("imp_title"), self.import_dialog)
        b = m.addMenu(icon("fa6s.box-archive"), t("cl_backup"))
        b.addAction(icon("fa6s.floppy-disk", "primary"), t("bk_create"), self.backup_create)
        b.addAction(icon("fa6s.rotate-left", "orange"), t("bk_restore"), self.backup_restore)
        m.addSeparator()
        pw = m.addMenu(icon("fa6s.moon"), t("pw_menu"))
        grp = QActionGroup(pw)
        for kind in ("none", "sleep", "hibernate", "shutdown"):
            a = pw.addAction(t("pw_" + kind))
            a.setCheckable(True)
            grp.addAction(a)
            a.setChecked(self.after_done == kind)
            a.triggered.connect(lambda _=False, k=kind: self.set_after_done(k))
        lm = m.addMenu(icon("fa6s.globe"), t("cl_language"))
        grp = QActionGroup(lm)
        for code, name in (("ru", "Русский"), ("en", "English")):
            a = lm.addAction(name)
            a.setCheckable(True)
            grp.addAction(a)
            a.setChecked(self.cfg.get("language", "ru") == code)
            a.triggered.connect(lambda _=False, c=code: self.set_language(c))
        m.addAction(icon("fa6s.circle-info"), t("about") + "\tF1", self.about_dialog)
        m.addAction(icon("fa6s.power-off", "danger"), t("quit") + "\tCtrl+Q", self.request_quit)

    def _build_tab_more(self) -> None:
        """«⋯» at the end of the tabs: the pages that have no tab while the panel is narrow."""
        b = self.tab_more = QToolButton()
        b.setObjectName("iconBtn")
        b.setCursor(Qt.PointingHandCursor)
        b.setIconSize(QSize(14, 14))
        b.setToolTip(t("cl_more"))
        b.setPopupMode(QToolButton.InstantPopup)
        self._themed_icon(b.setIcon, "fa6s.ellipsis", "tool_ic")
        m = QMenu(b)

        def fill():
            from .ui import icon
            m.clear()
            for i in range(self.tabs.count()):
                if self.tabs.widget(i) is self.details_page or self.tabs.isTabVisible(i):
                    continue
                m.addAction(icon(self._tab_icons[i], "secondary"), self.tabs.tabText(i),
                            lambda i=i: (self.tabs.setTabVisible(i, True), self.tabs.setCurrentIndex(i)))
        m.aboutToShow.connect(fill)
        b.setMenu(m)
        b.hide()
        self.tabs.setCornerWidget(b, Qt.TopRightCorner)

    # ── switching ───────────────────────────────────────────────
    def _leave_clean(self) -> None:
        """Before another look lays the window out: give back what was moved."""
        if not self._clean_on:
            return
        self._clean_on = False
        hh = self.table.horizontalHeader()
        self._clean_table = hh.saveState()
        self.table.setItemDelegateForColumn(self._c_name, QStyledItemDelegate(self.table))
        if self._clean_table_saved is not None:
            hh.restoreState(self._clean_table_saved)
        self._clean_table_saved = None
        self._side_trees(False)
        self.hsplit.insertWidget(0, self.sidebar)
        self.hsplit.setSizes([215, 1000])
        self.side_box.hide()
        self.speed_strip.hide()
        self.sb_note.hide()
        head = self.head_card.layout()
        for w in (self.power_pill, self.update_pill):
            head.insertWidget(self._pill_at, w)
        self.head_card.show()
        for b in self._clean_tools:
            b.hide()
        self._main_lay.setContentsMargins(16, 14, 16, 12)
        self._main_lay.setSpacing(12)
        self._actions_lay.setContentsMargins(0, 0, 0, 0)
        self.search.setPlaceholderText(t("search_ph2"))
        for cb, w in self._combos():
            cb.setMinimumWidth(w)
            cb.setMaximumWidth(16777215)
        self.split.setOrientation(Qt.Vertical)
        self.split.setHandleWidth(self._handle)
        self.split.setStretchFactor(1, 0)
        self.split.setSizes([470, 210])
        self._split_mat = False
        self._clean_side = None
        self.details_box.setMinimumWidth(0)
        self.tab_more.hide()
        for i in range(self.tabs.count()):
            self.tabs.setTabVisible(i, self.tabs.widget(i) is not self.details_page)
        self.table.verticalHeader().setDefaultSectionSize(self._row_height())

    def _enter_clean(self) -> None:
        """After the common part of _sync_card_mode; also runs on every light / dark switch."""
        from . import ui
        hh = self.table.horizontalHeader()
        if not self._clean_on:
            self._clean_on = True
            self._clean_table_saved = hh.saveState()
            if self._clean_table is None or not hh.restoreState(self._clean_table):
                self._clean_default_columns()
            self.table.setItemDelegateForColumn(self._c_name, NameDelegate(self.table))
            self._side_lay.addWidget(self.sidebar, 1)
            for w in (self.power_pill, self.update_pill):          # the header is hidden, these are not
                self._actions_lay.insertWidget(self._actions_lay.indexOf(self.search), w)
            self._main_lay.setContentsMargins(0, 0, 0, 0)
            self._main_lay.setSpacing(0)
            self._actions_lay.setContentsMargins(16, 11, 14, 11)
            self.split.setHandleWidth(5)
            self.split.setStretchFactor(0, 1)
            self.split.setStretchFactor(1, 0)
        self.head_card.hide()
        for k in self.kpis:
            k.hide()
        for w in (self.b_new, self.sb_btn, self.compact_btn, self.det_btn, self.fs_btn, self.xl_btn):
            w.hide()
        for b in self._clean_tools:
            b.show()
        self.search.setPlaceholderText(t("cl_search"))
        for cb, _w in self._combos():
            cb.setMinimumWidth(118)
            cb.setMaximumWidth(132)
        self.sb_note.show()
        self.side_box.setVisible(not self.sidebar.isHidden())
        self.speed_strip.setVisible(bool(self.cfg.get("clean_strip")))
        self.table.verticalHeader().setDefaultSectionSize(self._row_height())
        self._place_details()
        self._fit_name()
        if isinstance(self.table.model(), ui.FilterProxy):
            self.table.viewport().update()

    def _combos(self) -> tuple:
        return (self.tracker_combo, 190), (self.cat_combo, 170), (self.tag_combo, 150)

    def eventFilter(self, obj, ev):
        if obj is self.main_box and ev.type() == QEvent.Resize:       # window, filter column, another look
            self._place_details()
            self._fit_toolbar()
        return super().eventFilter(obj, ev)

    def _row_height(self) -> int:
        from . import ui
        if self._card_on:
            return ui.RedCardDelegate.H if theme.current_style == "red" else ui.MaterialCardDelegate.H
        if is_on():
            return ROW_COMPACT if ui.ProgressDelegate.compact else ROW
        return 26 if ui.ProgressDelegate.compact else 38

    def _clean_default_columns(self) -> None:
        from . import ui
        hh = self.table.horizontalHeader()
        hh.restoreState(self._default_header)
        shown = ((ui.C_SIZE, 76), (ui.C_STATE, 92), (ui.C_DOWN, 86), (ui.C_UP, 86), (ui.C_ETA, 78), (ui.C_RATIO, 74))
        keep = {ui.C_NAME, *(c for c, _w in shown)}
        for c in range(len(ui.COLS)):
            hh.setSectionHidden(c, c not in keep)
        for c, w in shown:
            hh.resizeSection(c, w)
        hh.moveSection(hh.visualIndex(ui.C_ETA), hh.visualIndex(ui.C_RATIO))

    def _place_details(self) -> None:
        """Details beside the list, or under it when the window is too narrow for both."""
        if not self._clean_on or not self.isVisible():     # the real width is known once the window is shown
            return
        beside = self.main_box.width() >= self.DETAILS_BESIDE
        if beside != self._clean_side:
            old = self._clean_side
            if old is not None:
                self._clean_split[old] = self.split.sizes()
            want = Qt.Horizontal if beside else Qt.Vertical
            kept = old is None and getattr(self, "_split_restored", None) == want     # sizes from the last run
            self._clean_side = beside
            self.details_box.setMinimumWidth(330 if beside else 0)
            if not kept:
                self.split.setOrientation(want)
                w, h = max(700, self.main_box.width()), max(400, self.split.height())
                self.split.setSizes(self._clean_split.get(beside) or ([w - 340, 340] if beside else [h - 240, 240]))
            self._split_restored = None
            self._side_trees(beside)
        self._clean_tabs()

    def _side_trees(self, narrow: bool) -> None:
        """Files and Trackers in the narrow panel: only the columns that fit; the user's layout is kept aside."""
        for name, tree, hide, widths in (("files", self.files_tbl, (1, 3), {2: 112}),
                                         ("tr", self.tr_tbl, (1, 2), {0: 170, 3: 150})):
            if narrow and name not in self._hdr_saved:
                self._hdr_saved[name] = tree.header().saveState()
                for c in hide:
                    tree.setColumnHidden(c, True)
                for c, w in widths.items():
                    tree.header().resizeSection(c, w)
            elif not narrow and name in self._hdr_saved:
                tree.header().restoreState(self._hdr_saved.pop(name))
                for c in range(tree.columnCount()):
                    tree.setColumnHidden(c, False)

    def _core_tabs(self) -> tuple:
        return self.summary_page, self.files_tbl, self.tr_tbl, self.peers_page

    def _clean_tabs(self) -> None:
        if not self._clean_on:
            return
        cur = self.tabs.currentWidget()
        core = self._core_tabs()
        if cur not in core:                    # room for a long title: the rest is one click away in «⋯»
            core = core[:2]
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            on = w is not self.details_page and (not self._clean_side or w in core or w is cur)
            if self.tabs.isTabVisible(i) != on:
                self.tabs.setTabVisible(i, on)
        self.tab_more.setVisible(bool(self._clean_side))

    def set_clean_strip(self, on: bool) -> None:
        self.cfg["clean_strip"] = on
        self.speed_strip.setVisible(on and self._clean_on)

    # ── summary ─────────────────────────────────────────────────
    CLEAN_MAIN = ("gen_eta", "gen_downloaded", "gen_uploaded", "gen_conn", "gen_ratio", "gen_size", "gen_left",
                  "gen_path", "gen_tracker", "gen_error")
    CLEAN_MORE = ("gen_dl_speed", "gen_ul_speed", "gen_dl_limit", "gen_ul_limit", "gen_seed_limits", "gen_hnr",
                  "gen_active", "gen_added", "gen_completed", "gen_cat", "gen_tags", "gen_private", "gen_files",
                  "gen_piece_info", "gen_hash1", "gen_hash2", "gen_creator", "gen_created", "gen_comment")

    def _build_clean_summary(self) -> QScrollArea:
        from . import details
        from .ui import SpeedGraph, _ElideLabel
        self.g = {}
        self._sum_style = "clean"
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(16, 12, 14, 12)
        v.setSpacing(6)
        name = self.g["gen_name"] = QLabel()
        name.setObjectName("cleanName")
        name.setWordWrap(True)
        name.setMinimumWidth(40)
        name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(name)
        self.sum_speed = QLabel("—")
        self.sum_speed.setObjectName("cleanSpeed")
        self.sum_speed.setTextFormat(Qt.RichText)
        v.addWidget(self.sum_speed)
        self.sum_graph = SpeedGraph(compact=True)
        self.sum_graph.setFixedHeight(92)
        v.addWidget(self.sum_graph)
        v.addSpacing(4)
        self.sum_states, self.sum_avail = details.StateBar(), details.AvailBar()
        self.sum_have, self.sum_copies = QLabel(), QLabel()
        for key, note, bar in (("cl_pieces", self.sum_have, self.sum_states), ("gen_avail", self.sum_copies, self.sum_avail)):
            row = QHBoxLayout()
            lab = QLabel(t(key))
            lab.setObjectName("rowLbl")
            note.setObjectName("rowLbl")
            row.addWidget(lab)
            row.addStretch()
            row.addWidget(note)
            v.addLayout(row)
            v.addWidget(bar)
        for title, keys in (("", self.CLEAN_MAIN), (t("cl_more_info"), self.CLEAN_MORE)):
            if title:
                lab = QLabel(title)
                lab.setObjectName("cleanSection")
                lab.setIndent(0)
                v.addWidget(lab)
            grid = QGridLayout()
            grid.setContentsMargins(0, 4, 0, 0)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(9)
            for i, k in enumerate(keys):
                lab = QLabel(t({"gen_dl_speed": "cl_avg_dl", "gen_ul_speed": "cl_avg_ul"}.get(k, k)))
                lab.setObjectName("rowLbl")
                val = self.g[k] = _ElideLabel()
                val.setObjectName("rowVal")
                val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                grid.addWidget(lab, i, 0)
                grid.addWidget(val, i, 1)
            grid.setColumnStretch(1, 1)
            v.addLayout(grid)
        v.addStretch()
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setWidget(inner)
        return sc

    @staticmethod
    def _speed_html(down: str, up: str) -> str:
        dark = theme.current_name == "dark"
        a, b = (C["primary_text"], C["success_text"]) if dark else (C["primary"], C["success"])
        return (f'<span style="color:{a}; font-size:15pt; font-weight:600">↓ {down}/s</span>&nbsp;&nbsp;&nbsp;'
                f'<span style="color:{b}; font-size:11pt; font-weight:600">↑ {up}/s</span>')
