"""Qt (PySide6) user interface in the ArtCore style."""
from __future__ import annotations

import html
import os
import platform
import shutil
import socket
from collections import deque
from datetime import datetime

import qtawesome as qta
from PySide6.QtCore import (Qt, QPoint, QRect, QAbstractTableModel, QModelIndex, QTimer, QUrl, QThread,
                            Signal, QRectF, QSortFilterProxyModel, QSize, QTime, QPointF, QEvent)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap,
                           QPainterPath, QKeySequence, QGuiApplication, QFontMetrics, QPen, QLinearGradient)
from PySide6.QtWidgets import (QBoxLayout, QSizePolicy, QAbstractItemView, QAbstractScrollArea, QApplication, QButtonGroup, QCheckBox,
                               QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QTimeEdit,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QSpinBox, QSplitter, QStackedWidget, QStyle,
                               QStyledItemDelegate, QSystemTrayIcon, QTableView, QTableWidget,
                               QScrollArea, QTableWidgetItem, QTabWidget, QToolButton, QTreeWidget, QGraphicsDropShadowEffect,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from . import rss
from . import APP_TITLE, VERSION, clean, config, details, theme, winint
from .engine import (Engine, TorrentRow, create_torrent, torrent_files,
                     PRIO_SKIP, PRIO_NORMAL, PRIO_HIGH)
from .i18n import t
from . import widgets

C = theme.current   # live colour dict, updated in place on theme switch


# ============================================================
#  Formatting helpers
# ============================================================

class _ResponsiveGridWidget(QWidget):
    """Reflow summary tiles to fewer columns when the details pane is narrow."""

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self._items = items
        self._columns = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(8, 10, 8, 10)
        self._grid.setHorizontalSpacing(18)
        self._grid.setVerticalSpacing(16)
        self._reflow()

    def _reflow(self):
        width = max(1, self.width())
        columns = 2 if width < 560 else 3 if width < 900 else 4
        if columns == self._columns:
            return
        self._columns = columns
        while self._grid.count():
            self._grid.takeAt(0)
        row = col = 0
        for widget, full_width in self._items:
            if full_width:
                if col:
                    row += 1
                    col = 0
                self._grid.addWidget(widget, row, 0, 1, columns)
                row += 1
            else:
                self._grid.addWidget(widget, row, col)
                col += 1
                if col >= columns:
                    row += 1
                    col = 0
        for column in range(4):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()



def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def fmt_speed(n: int) -> str:
    return "" if n <= 0 else fmt_size(n) + "/s"


def fmt_eta(sec: int) -> str:
    if sec < 0:
        return "∞" if sec == -1 else ""
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m {s}s"


def fmt_ratio(r: float) -> str:
    return "∞" if r == float("inf") else f"{r:.2f}"


def app_icon(size: int = 256) -> QIcon:
    """Logo drawn in code: white 'A' on the site's primary blue."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    p.fillPath(path, QColor("#0d6efd"))
    f = QFont(theme.TITLE_FONT, int(size * 0.5))
    f.setWeight(QFont.Bold)
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, -size * 0.03, size, size), Qt.AlignCenter, "A")
    p.end()
    return QIcon(pm)


def icon(name: str, color_key: str = "secondary") -> QIcon:
    return qta.icon(name, color=C.get(color_key, color_key))


# ============================================================
#  Torrent table model + filter
# ============================================================

COLS = ["col_name", "col_size", "col_progress", "col_state", "col_down", "col_up",
        "col_seeds", "col_peers", "col_ratio", "col_eta", "col_tracker", "col_category", "col_tags",
        "col_done", "col_left", "col_total_down", "col_total_up", "col_sess_down", "col_sess_up", "col_queue"]
(C_NAME, C_SIZE, C_PROG, C_STATE, C_DOWN, C_UP, C_SEEDS, C_PEERS,
 C_RATIO, C_ETA, C_TRACKER, C_CAT, C_TAGS,
 C_DONE, C_LEFT, C_TDOWN, C_TUP, C_SDOWN, C_SUP, C_QUEUE) = range(len(COLS))
HIDDEN_COLS = (C_DONE, C_LEFT, C_TDOWN, C_TUP, C_SDOWN, C_SUP)   # off until switched on in the header menu
NO_TAG = "\x00none"
NO_CATEGORY = "\x00none"

# state → soft badge colours (.st-soft-*)
STATE_STYLE = {
    "downloading": ("primary_subtle", "primary_text"),
    "metadata":    ("warning_subtle", "warning_text"),
    "checking":    ("warning_subtle", "warning_text"),
    "seeding":     ("success_subtle", "success_text"),
    "finished":    ("success_subtle", "success_text"),
    "paused":      ("warning_subtle", "warning_text"),
    "stopped":     ("muted_subtle",   "secondary"),
    "queued":      ("muted_subtle",   "secondary"),
    "error":       ("danger_subtle",  "danger_text"),
    "tracker_error": ("danger_subtle", "danger_text"),
    "moving":      ("info_subtle",    "info_text"),
    "missing":     ("danger_subtle",  "danger_text"),
}
STATE_ICON = {
    "downloading": "fa6s.arrow-down", "metadata": "fa6s.magnet", "checking": "fa6s.rotate",
    "seeding": "fa6s.arrow-up", "finished": "fa6s.check", "paused": "fa6s.pause", "stopped": "fa6s.stop",
    "queued": "fa6s.clock", "error": "fa6s.triangle-exclamation",
    "tracker_error": "fa6s.server", "moving": "fa6s.truck-moving", "missing": "fa6s.folder-closed",
}
FILTER_STATES = {
    "all":         None,
    "downloading": {"downloading", "metadata", "checking"},
    "seeding":     {"seeding", "finished"},
    "paused":      {"paused", "stopped", "queued", "missing"},
    "error":       {"error", "tracker_error", "missing"},
}
# Material look: three status tabs (All / Incomplete / Completed) go by progress, not by state
PROGRESS_FILTERS = {
    "incomplete": lambda r: r.progress < 1.0,
    "completed":  lambda r: r.progress >= 1.0,
}
MATERIAL_TABS = ("all", "incomplete", "completed")


def state_ok(r, key: str) -> bool:
    """Does torrent row `r` belong to the status filter `key`?"""
    if key in PROGRESS_FILTERS:
        return PROGRESS_FILTERS[key](r)
    states = FILTER_STATES[key]
    return states is None or r.state in states


def state_text(r) -> str:
    text = t("st_moving_pct", r.moving) if r.state == "moving" and r.moving > 0 else t("st_" + r.state)
    return t("forced_mark", text) if r.forced else text


class TorrentModel(QAbstractTableModel):
    name_icon = "state"          # name-column icon: state (BitComet arrows) | type (file kind)

    def __init__(self):
        super().__init__()
        self.rows: list[TorrentRow] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return t(COLS[section])
        if orientation == Qt.Horizontal and role == Qt.TextAlignmentRole and theme.current_style == "clean" \
                and section not in (C_NAME, C_STATE, C_TRACKER, C_CAT, C_TAGS):
            return int(Qt.AlignRight | Qt.AlignVCenter)          # over the numbers, not over the gap
        return None

    def data(self, index, role=Qt.DisplayRole):
        r = self.rows[index.row()]
        c = index.column()
        if role == Qt.DisplayRole and theme.current_style == "clean" and c in (C_SIZE, C_DOWN, C_UP):
            return clean.short(r.size) if c == C_SIZE else clean.speed(r.down_rate if c == C_DOWN else r.up_rate)
        if role == Qt.DisplayRole:
            return {
                C_NAME: r.name, C_SIZE: fmt_size(r.size), C_PROG: f"{r.progress * 100:.1f}%",
                C_STATE: state_text(r),
                C_DOWN: ("↓ " + fmt_speed(r.down_rate)) if r.down_rate > 0 else "",
                C_UP: ("↑ " + fmt_speed(r.up_rate)) if r.up_rate > 0 else "",
                C_SEEDS: str(r.seeds), C_PEERS: str(r.peers), C_RATIO: fmt_ratio(r.ratio),
                C_ETA: fmt_eta(r.eta) if r.eta >= 0 and r.progress < 1 else "", C_TRACKER: r.tracker_host,
                C_CAT: r.category, C_TAGS: ", ".join(r.tags),
                C_DONE: fmt_size(r.done), C_LEFT: fmt_size(max(0, r.size - r.done)) if r.size > r.done else "",
                C_TDOWN: fmt_size(r.downloaded), C_TUP: fmt_size(r.uploaded),
                C_SDOWN: fmt_size(r.sess_down) if r.sess_down else "", C_SUP: fmt_size(r.sess_up) if r.sess_up else "",
                C_QUEUE: str(r.order) + (" ⚡" if r.forced else ""),
            }[c]
        if role == Qt.UserRole:  # sort key
            return {
                C_NAME: r.name.lower(), C_SIZE: r.size, C_PROG: r.progress, C_STATE: r.state,
                C_DOWN: r.down_rate, C_UP: r.up_rate, C_SEEDS: r.seeds, C_PEERS: r.peers,
                C_RATIO: r.ratio if r.ratio != float("inf") else 1e18,
                C_ETA: r.eta if r.eta >= 0 else 1e18, C_TRACKER: r.tracker_host,
                C_CAT: r.category.lower(), C_TAGS: ", ".join(r.tags).lower(),
                C_DONE: r.done, C_LEFT: max(0, r.size - r.done), C_TDOWN: r.downloaded, C_TUP: r.uploaded,
                C_SDOWN: r.sess_down, C_SUP: r.sess_up,
                C_QUEUE: r.order,
            }[c]
        if role == Qt.ForegroundRole:
            dark = theme.current_name == "dark"
            if c == C_DOWN and r.down_rate > 0:
                return QColor(C["primary_text"] if dark else C["primary"])
            if c == C_UP and r.up_rate > 0:
                return QColor(C["success_text"] if dark else C["success"])
            if c in (C_TRACKER, C_ETA, C_SIZE, C_CAT, C_TAGS, C_LEFT):
                return QColor(C["secondary"])
            if c == C_RATIO and (r.uploaded or r.downloaded):
                if r.ratio >= 1:
                    return QColor(C["success_text"] if dark else C["success"])
                if r.ratio < 0.5 and r.progress >= 1:          # finished but gave back little
                    return QColor(C["orange"])
            if c in (C_SEEDS, C_PEERS) and not (r.seeds if c == C_SEEDS else r.peers):
                return QColor(C["secondary"])
        if role == Qt.DecorationRole:
            if c == C_NAME:
                if TorrentModel.name_icon == "type":
                    return widgets.torrent_icon(r.kind)
                return widgets.state_icon(r.state, r.progress >= 1)
            if c == C_CAT and r.category:
                return widgets.icon("fa6s.tag", "purple")
            if c == C_TAGS and r.tags:
                return widgets.icon("fa6s.hashtag", "teal")
            if c == C_TRACKER and r.tracker_host:
                return widgets.icon("fa6s.globe" if r.tracker_host != "DHT" else "fa6s.diagram-project", "info")
        if role == Qt.FontRole and c in (C_NAME, C_DOWN, C_UP):
            f = QFont()
            f.setWeight(QFont.DemiBold)
            return f
        if role == Qt.ToolTipRole:
            if r.missing and c in (C_STATE, C_NAME, C_PROG):
                return t("missing_tip", r.missing)
            if c == C_STATE and r.hnr and not r.error:
                return t("hnr_tip", r.hnr)
            if c in (C_STATE, C_QUEUE) and r.forced and not r.error:
                return t("forced_tip")
            return r.error or (r.name if c == C_NAME else None)
        if role == Qt.TextAlignmentRole and c == C_QUEUE:
            return int(Qt.AlignCenter)
        if role == Qt.TextAlignmentRole and c not in (C_NAME, C_STATE, C_TRACKER, C_CAT, C_TAGS):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def update(self, new_rows: list[TorrentRow]) -> None:
        """Update in place so selection/sorting survive the 1 s refresh."""
        new_by_key = {r.key: r for r in new_rows}
        for i in range(len(self.rows) - 1, -1, -1):
            if self.rows[i].key not in new_by_key:
                self.beginRemoveRows(QModelIndex(), i, i)
                del self.rows[i]
                self.endRemoveRows()
        known = set()
        for i, r in enumerate(self.rows):
            self.rows[i] = new_by_key[r.key]
            known.add(r.key)
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(COLS) - 1))
        added = [r for r in new_rows if r.key not in known]
        if added:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows) + len(added) - 1)
            self.rows.extend(added)
            self.endInsertRows()


class FilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.state = "all"
        self.tracker = ""
        self.category = ""
        self.tag = ""
        self.text = ""
        self.sidebar: dict | None = None     # FilterSidebar.active while the sidebar is on
        self.setSortRole(Qt.UserRole)

    def set_filter(self, state=None, tracker=None, text=None, category=None, tag=None):
        if tag is not None:
            self.tag = tag
        if category is not None:
            self.category = category
        if state is not None:
            self.state = state
        if tracker is not None:
            self.tracker = tracker
        if text is not None:
            self.text = text.lower().strip()
        self.invalidateFilter()

    def set_sidebar(self, active: dict | None):
        self.sidebar = active
        self.invalidateFilter()

    def _text_ok(self, r) -> bool:
        """Name (every word, any order) or the start of the info-hash."""
        if not self.text:
            return True
        name = r.name.lower()
        if all(w in name for w in self.text.split()):
            return True
        return len(self.text) >= 6 and r.key.startswith(self.text)

    def filterAcceptsRow(self, row, parent):
        r = self.sourceModel().rows[row]
        if self.sidebar is not None:
            from .panels import sidebar_match
            return sidebar_match(r, self.sidebar) and self._text_ok(r)
        return (state_ok(r, self.state)
                and (not self.tracker or r.tracker_host == self.tracker)
                and (not self.category or r.category == ("" if self.category == NO_CATEGORY else self.category))
                and (not self.tag or (not r.tags if self.tag == NO_TAG else self.tag in r.tags))
                and self._text_ok(r))


def _row_of(index) -> TorrentRow:
    m = index.model()
    src = m.mapToSource(index) if isinstance(m, QSortFilterProxyModel) else index
    return src.model().rows[src.row()]


def _paint_cell_bg(painter, option):
    if option.state & QStyle.State_Selected:
        painter.fillRect(option.rect, QColor(C["selection"]))
    painter.setPen(QColor(C["border_soft"]))
    painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())


PROGRESS_COLORS = {   # state → (start, end) of the bar gradient
    "downloading": ("primary", "info"), "metadata": ("warning", "orange"), "checking": ("warning", "orange"),
    "seeding": ("success", "teal"), "finished": ("success", "teal"),
    "paused": ("warning", "warning"), "stopped": ("secondary", "secondary"), "queued": ("secondary", "secondary"),
    "error": ("danger", "pink"), "tracker_error": ("danger", "pink"),
}


def _bar_state(r) -> str:
    """State the progress bar is coloured by. A tracker refusing the announce says nothing about
    the data: the bar keeps the colour of a download / finished torrent, only the status is red."""
    if r.state == "tracker_error":
        return "seeding" if r.progress >= 1 else "downloading"
    return r.state


class ProgressDelegate(QStyledItemDelegate):
    """Rounded pill bar with the percentage inside: dark text over the empty part,
    white over the filled part. Gradient by state, light stripes while downloading."""
    H = 16

    style = "classic"            # classic (qBittorrent) | rounded — Settings → View
    compact = False              # compact list: lower rows, thinner bars

    def paint(self, painter, option, index):
        if ProgressDelegate.style == "classic":
            return self._paint_classic(painter, option, index)
        if ProgressDelegate.style == "thin":
            return self._paint_thin(painter, option, index)
        from PySide6.QtGui import QLinearGradient
        r = _row_of(index)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        _paint_cell_bg(painter, option)
        rect = option.rect.adjusted(8, 0, -10, 0)
        hgt = 12 if ProgressDelegate.compact else self.H
        bar = QRectF(rect.left(), rect.center().y() - hgt / 2 + 0.5, rect.width(), hgt)
        rad = self.H / 2
        track = QPainterPath(); track.addRoundedRect(bar, rad, rad)
        painter.setPen(Qt.NoPen)
        painter.fillPath(track, QColor(C["secondary_bg"]))
        p = max(0.0, min(1.0, r.progress))
        a, b = PROGRESS_COLORS.get(_bar_state(r), ("primary", "info"))
        if theme.current_style == "muted":
            b = a
        fill = QRectF(bar.left(), bar.top(), bar.width() * p, bar.height())
        if p > 0:
            g = QLinearGradient(fill.topLeft(), fill.topRight())
            ca, cb = QColor(C[a]), QColor(C[b])
            if r.state in ("paused", "stopped", "queued"):
                ca.setAlpha(150); cb.setAlpha(150)
            g.setColorAt(0, ca)
            g.setColorAt(1, cb)
            cut = QPainterPath(); cut.addRect(fill)
            fp = track.intersected(cut)              # a sliver at 2 % still follows the rounded track
            painter.fillPath(fp, g)
            if r.state == "downloading":           # light diagonal stripes = active
                painter.save()
                painter.setClipPath(fp)
                painter.setPen(QPen(QColor(255, 255, 255, 38), 4))
                x = fill.left() - fill.height()
                while x < fill.right():
                    painter.drawLine(QPointF(x, fill.bottom()), QPointF(x + fill.height(), fill.top()))
                    x += 10
                painter.restore()
            gloss = QLinearGradient(fill.topLeft(), fill.bottomLeft())   # soft top highlight
            gloss.setColorAt(0, QColor(255, 255, 255, 55))
            gloss.setColorAt(0.5, QColor(255, 255, 255, 0))
            painter.fillPath(fp, gloss)
        f = painter.font(); f.setPointSizeF(8); f.setWeight(QFont.DemiBold); painter.setFont(f)
        txt = "100%" if p >= 1 else f"{p * 100:.1f}%"
        painter.setPen(QColor(C["body"]))
        painter.drawText(bar, Qt.AlignCenter, txt)
        if p > 0:                                    # same text in white where the bar is filled
            painter.save()
            painter.setClipRect(fill)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(bar, Qt.AlignCenter, txt)
            painter.restore()
        painter.restore()

    def _paint_thin(self, painter, option, index):
        """Windows 11 ProgressBar: a 1 px track with a 3 px rounded fill, percentage on the right."""
        r = _row_of(index)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        _paint_cell_bg(painter, option)
        f = painter.font(); f.setPointSizeF(8.5); painter.setFont(f)
        p = max(0.0, min(1.0, r.progress))
        txt = "100%" if p >= 1 else f"{p * 100:.1f}%"
        tw = QFontMetrics(f).horizontalAdvance("100.0%") + 6
        rect = QRectF(option.rect).adjusted(8, 0, -8 - tw, 0)
        y = rect.center().y()
        painter.setPen(QPen(QColor(C["input_edge"] if "input_edge" in C else C["secondary"]), 1))
        painter.drawLine(QPointF(rect.left(), y + 0.5), QPointF(rect.right(), y + 0.5))
        if p > 0:
            key = self.CLASSIC.get(_bar_state(r), "primary")
            if key == "secondary":
                key = "warning" if r.state == "paused" else "secondary"
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(C[key]))
            painter.drawRoundedRect(QRectF(rect.left(), y - 1, max(3.0, rect.width() * p), 3), 1.5, 1.5)
        painter.setPen(QColor(C["secondary"] if p < 1 else C["body"]))
        painter.drawText(QRectF(rect.right() + 6, option.rect.top(), tw, option.rect.height()),
                         Qt.AlignRight | Qt.AlignVCenter, txt)
        painter.restore()

    CLASSIC = {"error": "danger", "tracker_error": "danger", "paused": "secondary",
               "stopped": "secondary", "queued": "secondary", "checking": "warning", "metadata": "warning"}

    def _paint_classic(self, painter, option, index):
        """qBittorrent-style: a flat rectangle the height of the row, solid fill,
        percentage centred — white over the filled part."""
        r = _row_of(index)
        painter.save()
        _paint_cell_bg(painter, option)
        pad = 3 if ProgressDelegate.compact else 6
        bar = QRectF(option.rect).adjusted(3, pad, -3, -pad)
        p = max(0.0, min(1.0, r.progress))
        painter.setPen(QPen(QColor(C["border"]), 1))
        painter.setBrush(QColor(C["body_bg"]))
        painter.drawRect(bar.adjusted(0.5, 0.5, -0.5, -0.5))
        fill = QRectF(bar.left(), bar.top(), bar.width() * p, bar.height())
        if p > 0:
            key = self.CLASSIC.get(_bar_state(r), "primary")
            painter.fillRect(fill.adjusted(1, 1, 0, -1) if p < 1 else bar.adjusted(1, 1, -1, -1), QColor(C[key]))
        f = painter.font(); f.setPointSizeF(8.5); painter.setFont(f)
        txt = "100%" if p >= 1 else f"{p * 100:.1f}%"
        painter.setPen(QColor(C["body"]))
        painter.drawText(bar, Qt.AlignCenter, txt)
        if p > 0:
            painter.save()
            painter.setClipRect(fill)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(bar, Qt.AlignCenter, txt)
            painter.restore()
        painter.restore()


class BadgeDelegate(QStyledItemDelegate):
    """Status as a soft pill badge (.st-badge .st-soft-*)."""
    def paint(self, painter, option, index):
        r = _row_of(index)
        if theme.current_style == "clean":
            return clean.paint_state(painter, option, r)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        _paint_cell_bg(painter, option)
        bg, fg = STATE_STYLE.get(r.state, ("muted_subtle", "secondary"))
        small = ProgressDelegate.compact
        f = painter.font(); f.setPointSizeF(8 if small else 8.5); f.setWeight(QFont.DemiBold); painter.setFont(f)
        text = state_text(r)
        fm = QFontMetrics(f)
        room = option.rect.width() - 12 - 36          # pill never spills past the cell
        if fm.horizontalAdvance(text) > room:
            text = fm.elidedText(text, Qt.ElideRight, max(room, 10))
        w = fm.horizontalAdvance(text) + 36
        ph = 16 if small else 20
        pill = QRectF(option.rect.left() + 6, option.rect.center().y() - ph / 2, w, ph)
        edge = QColor(C[fg]); edge.setAlpha(45)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(QColor(C[bg]))
        painter.drawRoundedRect(pill.adjusted(0.5, 0.5, -0.5, -0.5), ph / 2, ph / 2)
        ic = STATE_ICON.get(r.state, "fa6s.circle")
        painter.drawPixmap(int(pill.left() + 9), int(pill.center().y() - 5),
                           qta.icon(ic, color=C[fg]).pixmap(10, 10))
        painter.setPen(QColor(C[fg]))
        painter.drawText(pill.adjusted(16, 0, 0, 0), Qt.AlignCenter, text)
        if r.hnr and pill.right() + 18 < option.rect.right():       # still owes the tracker seeding time
            painter.drawPixmap(int(pill.right() + 6), int(pill.center().y() - 6),
                               qta.icon("fa6s.shield-halved", color=C["warning"]).pixmap(12, 12))
        painter.restore()


class MaterialCardDelegate(QStyledItemDelegate):
    """Material list item: round pause / play button, name, thin progress line and two small
    lines of status. Paints the whole row inside the name column (the other columns are hidden)."""
    H = 88
    BTN = 20          # radius of the round button

    def __init__(self, parent=None, on_toggle=None):
        super().__init__(parent)
        self.on_toggle = on_toggle

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.H)

    def _btn_rect(self, rect):
        return QRectF(rect.left() + 16, rect.center().y() - self.BTN, self.BTN * 2, self.BTN * 2)

    @staticmethod
    def _running(r) -> bool:
        return r.state not in ("paused", "stopped", "error")

    def paint(self, painter, option, index):
        r = _row_of(index)
        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(rect, QColor(C["selection"] if option.state & QStyle.State_Selected else C["body_bg"]))
        painter.setPen(QColor(C["border_soft"]))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        # round button
        b = self._btn_rect(rect)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["secondary_bg"]))
        painter.drawEllipse(b)
        ic = "fa6s.pause" if self._running(r) else "fa6s.play"
        painter.drawPixmap(int(b.center().x() - 8), int(b.center().y() - 8), qta.icon(ic, color=C["primary"]).pixmap(16, 16))
        left = int(b.right() + 16)
        right = rect.right() - 16
        w = right - left
        # name
        f = QFont(painter.font()); f.setPointSizeF(11); f.setWeight(QFont.Medium)
        painter.setFont(f)
        painter.setPen(QColor(C["emphasis"] if option.state & QStyle.State_Selected else C["body"]))
        name = QFontMetrics(f).elidedText(r.name, Qt.ElideMiddle, w)
        painter.drawText(QRectF(left, rect.top() + 9, w, 22), Qt.AlignLeft | Qt.AlignVCenter, name)
        # thin progress line
        p = max(0.0, min(1.0, r.progress))
        y = rect.top() + 38
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["border"]))
        painter.drawRoundedRect(QRectF(left, y, w, 3), 1.5, 1.5)
        if p > 0:
            key = ProgressDelegate.CLASSIC.get(_bar_state(r), "primary")
            if key == "secondary" and r.state == "paused":
                key = "warning"
            painter.setBrush(QColor(C[key]))
            painter.drawRoundedRect(QRectF(left, y, max(3.0, w * p), 3), 1.5, 1.5)
        # status lines
        small = QFont(painter.font()); small.setPointSizeF(9); small.setWeight(QFont.Normal)
        bold = QFont(small); bold.setWeight(QFont.DemiBold)
        fm = QFontMetrics(small)
        pct = "100%" if p >= 1 else f"{p * 100:.1f}%"
        painter.setFont(small)
        painter.setPen(QColor(C["primary_text"]))
        state = state_text(r)
        painter.drawText(QRectF(left, rect.top() + 47, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                         f"{state}  •  {pct}  •  {r.seeds} / {r.peers}")
        parts = [fmt_size(r.size)]
        if r.eta >= 0 and r.progress < 1:
            parts.append(fmt_eta(r.eta))
        painter.setPen(QColor(C["secondary"]))
        line = "  •  ".join(parts)
        painter.drawText(QRectF(left, rect.top() + 65, w, 18), Qt.AlignLeft | Qt.AlignVCenter, line)
        x = left + fm.horizontalAdvance(line) + 14
        painter.setFont(bold)
        if r.down_rate > 0:
            txt = "↓ " + fmt_speed(r.down_rate)
            painter.setPen(QColor(C["primary_text"] if theme.current_name == "dark" else C["primary"]))
            painter.drawText(QRectF(x, rect.top() + 65, w, 18), Qt.AlignLeft | Qt.AlignVCenter, txt)
            x += QFontMetrics(bold).horizontalAdvance(txt) + 12
        if r.up_rate > 0:
            painter.setPen(QColor(C["success_text"] if theme.current_name == "dark" else C["success"]))
            painter.drawText(QRectF(x, rect.top() + 65, w, 18), Qt.AlignLeft | Qt.AlignVCenter, "↑ " + fmt_speed(r.up_rate))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if (self.on_toggle and event.type() == QEvent.MouseButtonRelease
                and event.button() == Qt.LeftButton
                and self._btn_rect(option.rect).contains(event.position())):
            self.on_toggle(_row_of(index))
            return True
        return super().editorEvent(event, model, option, index)


RED_KIND_ICON = {"video": "fa6s.film", "audio": "fa6s.music", "image": "fa6s.image", "archive": "fa6s.file-zipper",
                 "disc": "fa6s.compact-disc", "book": "fa6s.book", "program": "fa6s.gamepad", "folder": "fa6s.folder",
                 "magnet": "fa6s.magnet", "subtitle": "fa6s.closed-captioning", "text": "fa6s.file-lines"}


class RedCardDelegate(QStyledItemDelegate):
    """ArtCore Red list item (like a track in ArtCore Music Mobile): a red tile with the content icon, the
    name, a gray line «size :: seeds :: ratio», a thin progress line; speed and percent on the right.
    With groups on, the first row of every tracker gets a red heading «TRACKER · n torrents · ratio · size»."""
    H = 66
    HEAD = 46

    def __init__(self, parent=None, groups=None):
        super().__init__(parent)
        self.groups = groups or (lambda: None)     # → {proxy row: (host, count, ratio, size)} or None

    def _head(self, index):
        g = self.groups()
        return g.get(index.row()) if g else None

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.H + (self.HEAD if self._head(index) else 0))

    def paint(self, painter, option, index):
        r = _row_of(index)
        full = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        dark = theme.current_name == "dark"
        painter.fillRect(full, QColor(C["body_bg"]))
        head = self._head(index)
        rect = QRect(full)
        if head:
            host, n, ratio, size = head
            hr = QRect(full.left(), full.top(), full.width(), self.HEAD)
            f = QFont(painter.font()); f.setPointSizeF(10.5); f.setBold(True)
            painter.setFont(f)
            painter.setPen(QColor(C["primary_text"] if dark else C["primary"]))
            painter.drawText(QRectF(hr.left() + 18, hr.top() + 8, hr.width() - 90, 20), Qt.AlignLeft | Qt.AlignVCenter,
                             host.upper())
            f2 = QFont(f); f2.setPointSizeF(8.5); f2.setBold(False)
            painter.setFont(f2)
            painter.setPen(QColor(C["secondary"]))
            painter.drawText(QRectF(hr.left() + 18, hr.top() + 26, hr.width() - 90, 16), Qt.AlignLeft | Qt.AlignVCenter,
                             f"{t('red_n_torrents', n)} · ↑ {ratio:.2f} · {fmt_size(size)}")
            f3 = QFont(f); f3.setPointSizeF(12)
            painter.setFont(f3)
            painter.setPen(QColor(C["primary_text"] if dark else C["primary"]))
            painter.drawText(QRectF(hr.right() - 70, hr.top() + 8, 52, 28), Qt.AlignRight | Qt.AlignVCenter, str(n))
            rect = QRect(full.left(), full.top() + self.HEAD, full.width(), full.height() - self.HEAD)
        sel = bool(option.state & QStyle.State_Selected)
        if sel:
            painter.fillRect(rect, QColor(C["selection"]))
        painter.setPen(QColor(C["border_soft"]))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        # the tile
        tile = QRectF(rect.left() + 16, rect.top() + 9, rect.height() - 18, rect.height() - 18)
        g = QLinearGradient(tile.topLeft(), tile.bottomRight())
        g.setColorAt(0, QColor("#8E1022")); g.setColorAt(1, QColor("#1A0A0E"))
        painter.setPen(Qt.NoPen); painter.setBrush(g)
        painter.drawRoundedRect(tile, 8, 8)
        ic = qta.icon(RED_KIND_ICON.get(r.kind, "fa6s.file"), color="#ffffff").pixmap(22, 22)
        painter.drawPixmap(int(tile.center().x() - 11), int(tile.center().y() - 11), ic)
        left = int(tile.right() + 14)
        right_w = 130
        w = rect.right() - left - right_w - 16
        # name and the gray line
        f = QFont(painter.font()); f.setPointSizeF(10.5); f.setBold(sel)
        painter.setFont(f)
        painter.setPen(QColor((C["primary_text"] if dark else C["primary"]) if sel else C["body"]))
        painter.drawText(QRectF(left, rect.top() + 9, w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(f).elidedText(r.name, Qt.ElideMiddle, w))
        small = QFont(painter.font()); small.setPointSizeF(8.5); small.setBold(False)
        painter.setFont(small)
        painter.setPen(QColor(C["secondary"]))
        bits = [fmt_size(r.size), state_text(r)]
        if r.progress < 1 and r.eta >= 0:
            bits.append(fmt_eta(r.eta))
        bits.append(t("red_seeds", r.seeds, r.peers))
        if r.progress >= 1:
            bits.append(t("red_ratio", f"{r.ratio:.2f}"))
        painter.drawText(QRectF(left, rect.top() + 29, w, 16), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(small).elidedText("  ::  ".join(bits), Qt.ElideRight, w))
        p = max(0.0, min(1.0, r.progress))
        if p < 1:
            y = rect.top() + 50
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(C["secondary_bg"]))
            painter.drawRoundedRect(QRectF(left, y, w + right_w - 30, 3), 1.5, 1.5)
            painter.setBrush(QColor(C["primary"] if r.state not in ("paused", "stopped", "queued", "missing")
                                    else C["secondary"]))
            painter.drawRoundedRect(QRectF(left, y, max(3.0, (w + right_w - 30) * p), 3), 1.5, 1.5)
        # right: speed, percent
        bold = QFont(small); bold.setBold(True); bold.setPointSizeF(9.5)
        rx = QRectF(rect.right() - right_w - 16, rect.top() + 8, right_w, 20)
        painter.setFont(bold)
        if r.down_rate > 0:
            painter.setPen(QColor(C["primary_text"] if dark else C["primary"]))
            painter.drawText(rx, Qt.AlignRight | Qt.AlignVCenter, "↓ " + fmt_speed(r.down_rate))
        elif r.up_rate > 0:
            painter.setPen(QColor(C["success"]))
            painter.drawText(rx, Qt.AlignRight | Qt.AlignVCenter, "↑ " + fmt_speed(r.up_rate))
        painter.setFont(small)
        painter.setPen(QColor(C["secondary"]))
        painter.drawText(QRectF(rx.left(), rect.top() + 28, right_w, 18), Qt.AlignRight | Qt.AlignVCenter,
                         "100%" if p >= 1 else f"{p * 100:.1f}%")
        painter.restore()


class PeerCardDelegate(QStyledItemDelegate):
    """Material peer row: address on top, a small gray line (progress, speeds, client) below.
    Reads the other cells of the same row, so menus and sorting keep working on real data."""
    H = 54

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect
        painter.fillRect(rect, QColor(C["selection"] if option.state & QStyle.State_Selected else C["body_bg"]))
        painter.setPen(QColor(C["border_soft"]))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        g = lambda col: str(index.siblingAtColumn(col).data(Qt.DisplayRole) or "")
        seed = index.data(Qt.DecorationRole)
        x = rect.left() + 16
        if isinstance(seed, QIcon):
            painter.drawPixmap(x, int(rect.top() + 11), seed.pixmap(16, 16))
            x += 26
        f = QFont(painter.font()); f.setPointSizeF(10.5); f.setWeight(QFont.Medium)
        painter.setFont(f)
        painter.setPen(QColor(C["body"]))
        painter.drawText(QRectF(x, rect.top() + 7, rect.width() - x - 16, 22), Qt.AlignLeft | Qt.AlignVCenter, g(0))
        f2 = QFont(f); f2.setPointSizeF(9); f2.setWeight(QFont.Normal)
        painter.setFont(f2)
        painter.setPen(QColor(C["secondary"]))
        line = "  •  ".join(x_ for x_ in (g(3), "↓ " + g(6), "↑ " + g(7), g(2), g(1)) if x_.strip(" ↓↑"))
        painter.drawText(QRectF(x, rect.top() + 29, rect.width() - x - 16, 18), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(f2).elidedText(line, Qt.ElideRight, rect.width() - x - 16))
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.H)


class MaterialTreeDelegate(QStyledItemDelegate):
    """Material two-line rows for the Files and Trackers trees (other columns hidden).
    mode "files": name, thin progress line, "size • priority"; mode "trackers": URL, state line."""
    H = 54

    def __init__(self, parent, mode: str, on_check=None):
        super().__init__(parent)
        self.mode = mode
        self.on_check = on_check

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.H)

    @staticmethod
    def _leaves(item):
        """File indices + 'wanted' flags under a tree item (a file counts for itself)."""
        out = []
        idx = item.data(0, Qt.UserRole)
        if idx is not None:
            out.append((idx, item.text(3) != t("prio_skip")))
        for i in range(item.childCount()):
            out.extend(MaterialTreeDelegate._leaves(item.child(i)))
        return out

    def _cb_rect(self, rect):
        return QRectF(rect.right() - 36, rect.center().y() - 9, 18, 18)

    def editorEvent(self, event, model, option, index):
        if (self.mode == "files" and self.on_check and event.type() == QEvent.MouseButtonRelease
                and event.button() == Qt.LeftButton
                and self._cb_rect(option.rect).adjusted(-10, -10, 10, 10).contains(event.position())):
            item = self.parent().itemFromIndex(index.siblingAtColumn(0))
            leaves = self._leaves(item) if item is not None else []
            if leaves:
                self.on_check([i for i, _ in leaves], not all(on for _, on in leaves))
            return True
        return super().editorEvent(event, model, option, index)

    def paint(self, painter, option, index):
        g = lambda col: str(index.siblingAtColumn(col).data(Qt.DisplayRole) or "")
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect
        sel = bool(option.state & QStyle.State_Selected)
        painter.fillRect(rect, QColor(C["selection"] if sel else C["body_bg"]))
        painter.setPen(QColor(C["border_soft"]))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        x, w_all = rect.left() + 10, rect.width()
        ic = index.data(Qt.DecorationRole)
        if not isinstance(ic, QIcon) and self.mode == "trackers":
            ic = index.siblingAtColumn(3).data(Qt.DecorationRole)      # announce endpoints: their status icon
        if isinstance(ic, QIcon):
            painter.drawPixmap(x, int(rect.center().y() - 10), ic.pixmap(20, 20))
            x += 30
        nxt, mn = (g(9), g(10)) if self.mode == "trackers" else ("", "")
        right_pad = 52 if self.mode == "files" else (190 if (nxt or mn) else 16)
        w = rect.right() - x - right_pad
        f = QFont(painter.font()); f.setPointSizeF(10.5); f.setWeight(QFont.Medium)
        painter.setFont(f)
        skipped = self.mode == "files" and index.siblingAtColumn(3).data(Qt.DisplayRole) == t("prio_skip")
        painter.setPen(QColor(C["secondary"] if skipped else C["body"]))
        painter.drawText(QRectF(x, rect.top() + 6, w, 22), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(f).elidedText(g(0), Qt.ElideMiddle, w))
        f2 = QFont(f); f2.setPointSizeF(9); f2.setWeight(QFont.Normal)
        painter.setFont(f2)
        if self.mode == "files":
            pr = index.siblingAtColumn(2).data(Qt.UserRole)
            y = rect.top() + 31
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(C["border"]))
            painter.drawRoundedRect(QRectF(x, y, w, 3), 1.5, 1.5)
            if isinstance(pr, (int, float)) and pr > 0:
                painter.setBrush(QColor(C["primary"]))
                painter.drawRoundedRect(QRectF(x, y, max(3.0, w * float(pr)), 3), 1.5, 1.5)
                pct = f"{float(pr) * 100:.0f}%"
            else:
                pct = ""
            line = "  •  ".join(v for v in (pct, g(1), g(3)) if v)
            ytxt = rect.top() + 36
        else:       # trackers: coloured status ("OK" in green) under the URL, then peers / message
            st = index.siblingAtColumn(3).data(Qt.UserRole) or ""
            tone = {"working": "success", "updating": "primary", "tracker_error": "danger",
                    "not_working": "danger"}.get(st, "secondary")
            head = t("material_tr_ok") if st == "working" else g(3)
            rest = "  •  ".join(v for v in (g(4) and f"{g(4)}/{g(5)}/{g(6)}", g(8)) if v)
            line, ytxt = rest, rect.top() + 29
            fh = QFont(f2); fh.setWeight(QFont.DemiBold)
            painter.setFont(fh)
            painter.setPen(QColor(C[tone]))
            proto = g(2)
            if proto:                                   # BitTorrent protocol of this announce: v1 / v2
                fp = QFont(f2); fp.setPointSizeF(8); fp.setWeight(QFont.DemiBold)
                pw = QFontMetrics(fp).horizontalAdvance(proto) + 14
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(C["primary_subtle"]))
                painter.drawRoundedRect(QRectF(x, ytxt + 1, pw, 16), 8, 8)
                painter.setFont(fp)
                painter.setPen(QColor(C["primary_text"]))
                painter.drawText(QRectF(x, ytxt + 1, pw, 16), Qt.AlignCenter, proto)
                x += pw + 8
                painter.setFont(fh)
                painter.setPen(QColor(C[tone]))
            hw = QFontMetrics(fh).horizontalAdvance(head) + 8
            painter.drawText(QRectF(x, ytxt, hw, 18), Qt.AlignLeft | Qt.AlignVCenter, head)
            painter.setFont(f2)
            if rest:
                painter.setPen(QColor(C["secondary"]))
                painter.drawText(QRectF(x + hw, ytxt, max(0, w - hw), 18), Qt.AlignLeft | Qt.AlignVCenter,
                                 QFontMetrics(f2).elidedText("•  " + rest, Qt.ElideRight, int(max(0, w - hw))))
            line = ""
        painter.setPen(QColor(C["secondary"]))
        if line:
            painter.drawText(QRectF(x, ytxt, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                             QFontMetrics(f2).elidedText(line, Qt.ElideRight, w))
        if self.mode == "trackers" and (nxt or mn):    # countdown to the next announce, top right
            rx = QRectF(rect.right() - 180, rect.top() + 6, 164, 20)
            fb = QFont(f2); fb.setWeight(QFont.DemiBold)
            painter.setFont(fb)
            painter.setPen(QColor(C["primary_text"] if theme.current_name == "dark" else C["primary"]))
            if nxt:
                painter.drawText(rx, Qt.AlignRight | Qt.AlignVCenter, f"{t('tr_next')}  {nxt}")
            painter.setFont(f2)
            painter.setPen(QColor(C["secondary"]))
            if mn:
                painter.drawText(rx.translated(0, 20), Qt.AlignRight | Qt.AlignVCenter, f"{t('tr_min')}  {mn}")
        if self.mode == "files":                     # Material check box: file is / is not downloaded
            item = self.parent().itemFromIndex(index.siblingAtColumn(0))
            flags = [on for _, on in self._leaves(item)] if item is not None else []
            cb = self._cb_rect(rect)
            painter.setBrush(Qt.NoBrush)
            if flags and any(flags):
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(C["primary"]))
                painter.drawRoundedRect(cb, 3, 3)
                pen = QPen(QColor("#ffffff")); pen.setWidthF(2.0); pen.setCapStyle(Qt.RoundCap)
                painter.setPen(pen)
                if all(flags):
                    painter.drawLine(QPointF(cb.left() + 4, cb.center().y()), QPointF(cb.center().x() - 1, cb.bottom() - 5))
                    painter.drawLine(QPointF(cb.center().x() - 1, cb.bottom() - 5), QPointF(cb.right() - 4, cb.top() + 5))
                else:
                    painter.drawLine(QPointF(cb.left() + 4, cb.center().y()), QPointF(cb.right() - 4, cb.center().y()))
            else:
                pen = QPen(QColor(C["secondary"])); pen.setWidthF(2.0)
                painter.setPen(pen)
                painter.drawRoundedRect(cb.adjusted(1, 1, -1, -1), 3, 3)
        painter.restore()


class SettingsNavDelegate(QStyledItemDelegate):
    """Material settings list: round light-blue badge with the section icon, title next to it."""
    H = 56

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.H)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        r = option.rect
        sel = bool(option.state & QStyle.State_Selected)
        hov = bool(option.state & QStyle.State_MouseOver)
        if sel or hov:
            painter.fillRect(r, QColor(C["selection"] if sel else C["tertiary_bg"]))
        cx, cy = r.left() + 34, r.center().y()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["primary_subtle"]))
        painter.drawEllipse(QPointF(cx, cy), 19, 19)
        ic = index.data(Qt.DecorationRole)
        if isinstance(ic, QIcon):
            painter.drawPixmap(int(cx - 9), int(cy - 9), ic.pixmap(18, 18))
        f = QFont(painter.font()); f.setPointSizeF(10.5); f.setWeight(QFont.Medium if not sel else QFont.DemiBold)
        painter.setFont(f)
        painter.setPen(QColor(C["primary_text"] if sel else C["body"]))
        painter.drawText(QRectF(r.left() + 62, r.top(), r.width() - 70, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(f).elidedText(str(index.data(Qt.DisplayRole) or ""), Qt.ElideRight, r.width() - 74))
        painter.restore()


class _ElideLabel(QLabel):
    """One line, middle-elided to the available width (hashes); the tooltip has the whole text,
    a double click copies it."""
    def __init__(self):
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text: str) -> None:
        self._full = text or ""
        self.setToolTip(self._full)
        self._elide()

    def _elide(self) -> None:
        super().setText(QFontMetrics(self.font()).elidedText(self._full, Qt.ElideMiddle, max(20, self.width())))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def mouseDoubleClickEvent(self, e):
        QApplication.clipboard().setText(self._full)


class _SwitchRow(QWidget):
    """Material toggle row: bold title (and the switch at the right edge); a click anywhere toggles it."""
    def __init__(self, cb: QCheckBox, hint: str = ""):
        super().__init__()
        self.cb = cb
        text = cb.text()
        cb.setText("")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        left = QVBoxLayout(); left.setSpacing(1)
        self.lab = QLabel(text.replace("&&", "&"))
        self.lab.setWordWrap(True)
        self.lab.setStyleSheet("font-weight: 500;")
        # Let title clicks reach this row; QLabel otherwise consumes the mouse event.
        self.lab.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        left.addWidget(self.lab)
        self.hint = None
        if hint:
            self.hint = QLabel(hint); self.hint.setObjectName("meta"); self.hint.setWordWrap(True)
            self.hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            left.addWidget(self.hint)
        lay.addLayout(left, 1)
        lay.addWidget(cb, 0, Qt.AlignVCenter)
        self.setCursor(Qt.PointingHandCursor)
        cb.installEventFilter(self)
        self.lab.setEnabled(cb.isEnabled())

    def eventFilter(self, o, e):
        if o is self.cb and e.type() == QEvent.EnabledChange:
            self.lab.setEnabled(self.cb.isEnabled())
            if self.hint is not None:
                self.hint.setEnabled(self.cb.isEnabled())
        return False

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.cb.isEnabled() and not self.cb.geometry().contains(e.position().toPoint()):
            self.cb.toggle()
        super().mouseReleaseEvent(e)


def switchify(form: QFormLayout) -> None:
    """Material: every check box that spans a form row becomes a title + switch row."""
    for row in range(form.rowCount()):
        it = form.itemAt(row, QFormLayout.SpanningRole)
        w = it.widget() if it is not None else None
        if isinstance(w, QCheckBox) and w.text():
            form.setWidget(row, QFormLayout.SpanningRole, _SwitchRow(w))


# ============================================================
#  Small widgets
# ============================================================

def vsep() -> QFrame:
    f = QFrame()
    f.setObjectName("vsep")
    return f


def card() -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    return f


class KpiLine(QWidget):
    """Thin coloured bar under a KPI value (site style): how full the value is (speed vs. peak …)."""
    def __init__(self, tone: str):
        super().__init__()
        self.tone, self.frac = tone, 0.0
        self.setFixedHeight(5)
        self.setMinimumWidth(60)

    def set_fraction(self, f: float):
        f = max(0.0, min(1.0, f))
        if abs(f - self.frac) > 0.005:
            self.frac = f
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = self.rect()
        p.setBrush(QColor(C["border_soft"]))
        p.drawRoundedRect(r, 2.5, 2.5)
        if self.frac > 0:
            p.setBrush(QColor(C[theme.TONES[self.tone]]))
            p.drawRoundedRect(QRectF(0, 0, max(5.0, r.width() * self.frac), r.height()), 2.5, 2.5)


class Kpi(QFrame):
    """KPI tile. muted: gray with a faint corner icon (.st-kpi--muted);
    soft: coloured icon square + coloured value; vivid: gradient tile;
    site: like the profile page — icon square, big value, coloured line, large faded icon in the corner."""
    mode = "line"                # line: one low row | big: the tile of 1.0.64 (always big in the site style)

    def __init__(self, icon_name: str, tone: str):
        super().__init__()
        self.setObjectName("kpi")
        self.setProperty("tone", tone)
        self.icon_name, self.tone = icon_name, tone
        self._wm = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(12)
        self.ico_box = QLabel()
        self.ico_box.setObjectName("kpiIco")
        self.ico_box.setProperty("tone", tone)
        self.ico_box.setFixedSize(44, 44)
        self.ico_box.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.ico_box, 0, Qt.AlignTop)
        self.col = col = QBoxLayout(QBoxLayout.TopToBottom)
        col.setSpacing(1)
        self.val = QLabel("—"); self.val.setObjectName("kpiVal")
        self.lbl = QLabel(); self.lbl.setObjectName("kpiLbl")
        self.line = KpiLine(tone)
        col.addWidget(self.val)
        col.addWidget(self.lbl)
        col.addWidget(self.line)
        lay.addLayout(col, 1)
        self.ico = QLabel()
        self.ico.setStyleSheet("background: transparent;")
        lay.addWidget(self.ico)
        self.retheme()

    def retheme(self):
        style = theme.current_style
        fam = theme.TONES[self.tone]
        site = style == "site"
        self.ico_box.setVisible(style in ("soft", "site", "fluent", "material"))
        self.ico.setVisible(style not in ("soft", "site", "fluent", "material"))
        self.line.setVisible(site)
        low = self.mode == "line" and not site
        self.val.setProperty("low", low)
        self.layout().setContentsMargins(*((16, 14, 16, 14) if site else (10, 5, 10, 5) if low else (14, 10, 12, 10)))
        self.layout().setSpacing(9 if low else 12)
        self.col.setDirection(QBoxLayout.LeftToRight if low else QBoxLayout.TopToBottom)
        self.col.setSpacing(8 if low else 3 if site else 1)
        self.col.setStretch(1, 1 if low else 0)
        self.ico_box.setFixedSize(*((28, 28) if low else (44, 44)))
        if style in ("soft", "site", "fluent", "material"):
            col = C[fam + "_text"] if theme.current_name == "dark" else C[fam]
            px = 14 if low else 20
            self.ico_box.setPixmap(qta.icon(self.icon_name, color=col).pixmap(px, px))
        else:
            c = QColor("#ffffff" if style == "vivid" else C["secondary"])
            c.setAlpha(110 if style == "vivid" else 70)
            px = 20 if low else 34
            self.ico.setPixmap(qta.icon(self.icon_name, color=c).pixmap(px, px))
        self._wm = None
        if site:      # big faded icon, cut by the bottom-right corner
            c = QColor(C["secondary"])
            c.setAlpha(28 if theme.current_name == "dark" else 22)
            self._wm = qta.icon(self.icon_name, color=c).pixmap(96, 96)
        # dynamic-property selectors need a re-polish after a stylesheet change
        for w in (self, self.ico_box, self.val, self.lbl):
            w.style().unpolish(w)
            w.style().polish(w)
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._wm is not None:
            p = QPainter(self)
            p.setClipRect(self.rect().adjusted(1, 1, -1, -1))
            p.drawPixmap(self.width() - 80, self.height() - 62, self._wm)

    def set(self, val: str, lbl: str, frac: float | None = None):
        self.val.setText(val)
        self.lbl.setText(lbl)
        if frac is not None:
            self.line.set_fraction(frac)


class SpeedGraph(QWidget):
    """Download / upload history, drawn like the site's charts: soft areas, thin lines."""
    def __init__(self, compact: bool = False):
        super().__init__()
        self.down: deque[int] = deque(maxlen=3600)
        self.up: deque[int] = deque(maxlen=3600)
        self.span = 300          # seconds shown
        self.compact = compact   # small Summary graph: no axes, peak speed in the corner
        self.setMinimumHeight(70 if compact else 140)

    def push(self, down: int, up: int):
        self.down.append(down)
        self.up.append(up)
        if self.isVisible():
            self.update()

    def set_series(self, down: deque, up: deque):
        """Show someone else's history (a torrent's, or the global one) without copying it."""
        self.down, self.up = down, up
        if self.isVisible():
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = p.font(); f.setPointSizeF(8.5); p.setFont(f)
        fm = QFontMetrics(f)
        down = list(self.down)[-self.span:]
        up = list(self.up)[-self.span:]
        top = max(down + up + [10 * 1024]) * 1.15
        if self.compact:
            left, right, tp, bottom = 2, self.width() - 2, 2, self.height() - 2
        else:
            left, right, tp, bottom = 74, self.width() - 14, 30, self.height() - 22
        w, h = right - left, bottom - tp
        if self.compact:
            if theme.current_style != "clean":           # no frame there
                p.setPen(QPen(QColor(C["border"]), 1))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 6, 6)
            p.setPen(QPen(QColor(C["border_soft"]), 1))
            for i in range(1, 4):
                y = tp + h * i / 4
                p.drawLine(QPointF(left, y), QPointF(right, y))

        # grid + y labels
        p.setPen(QPen(QColor(C["border_soft"]), 1))
        for i in range(0 if self.compact else 5):
            y = tp + h * i / 4
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor(C["secondary"]))
            p.drawText(QRectF(0, y - 8, left - 8, 16), Qt.AlignRight | Qt.AlignVCenter,
                       fmt_size(top * (4 - i) / 4) + "/s")
            p.setPen(QPen(QColor(C["border_soft"]), 1))
        # x labels
        p.setPen(QColor(C["secondary"]))
        mins = self.span // 60
        if not self.compact:
            p.drawText(QRectF(left, bottom + 4, 80, 16), Qt.AlignLeft, f"-{mins} min")
            p.drawText(QRectF(right - 80, bottom + 4, 80, 16), Qt.AlignRight, "0")

        def series(vals, color_key):
            if len(vals) < 2:
                return
            step = w / (self.span - 1)
            x0 = right - step * (len(vals) - 1)
            pts = [QPointF(x0 + i * step, bottom - h * v / top) for i, v in enumerate(vals)]
            area = QPainterPath(QPointF(pts[0].x(), bottom))
            for pt in pts:
                area.lineTo(pt)
            area.lineTo(QPointF(pts[-1].x(), bottom))
            fill = QColor(C[color_key]); fill.setAlpha(40)
            p.fillPath(area, fill)
            line = QPainterPath(pts[0])
            for pt in pts[1:]:
                line.lineTo(pt)
            p.setPen(QPen(QColor(C[color_key]), 1.6))
            p.drawPath(line)

        series(down, "primary")
        series(up, "success")
        if self.compact:
            if theme.current_style == "clean":
                p.end()
                return
            p.setPen(QColor(C["secondary"]))
            p.drawText(QRectF(left + 6, tp + 2, w - 12, 16), Qt.AlignRight, fmt_size(top / 1.15) + "/s")
            p.end()
            return

        # legend with current values
        x = left
        for key, vals, label in (("primary", down, t("kpi_down")), ("success", up, t("kpi_up"))):
            p.setPen(Qt.NoPen); p.setBrush(QColor(C[key]))
            p.drawEllipse(QPointF(x + 5, 14), 4, 4)
            txt = f"{label}  {fmt_size(vals[-1] if vals else 0)}/s"
            p.setPen(QColor(C["body"]))
            p.drawText(QPointF(x + 14, 18), txt)
            x += 14 + fm.horizontalAdvance(txt) + 24
        p.end()


class PieceBar(QWidget):
    """Which pieces are already here — one thin rounded bar."""
    def __init__(self):
        super().__init__()
        self.pieces: list[bool] = []
        self.done = False
        self.setFixedHeight(14)

    def set_pieces(self, pieces: list[bool], done: bool):
        self.pieces, self.done = pieces, done
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 2, self.width(), self.height() - 4)
        clip = QPainterPath(); clip.addRoundedRect(r, 5, 5)
        p.setClipPath(clip)
        p.fillRect(r, QColor(C["secondary_bg"]))
        n = len(self.pieces)
        if n:
            base = QColor(C["success" if self.done else "primary"])
            cols = max(1, int(r.width()))
            per = n / cols
            for x in range(cols):
                a, b = int(x * per), max(int((x + 1) * per), int(x * per) + 1)
                chunk = self.pieces[a:b]
                frac = sum(chunk) / len(chunk) if chunk else 0
                if frac:
                    c = QColor(base); c.setAlphaF(0.25 + 0.75 * frac)
                    p.fillRect(QRectF(r.left() + x, r.top(), 1.2, r.height()), c)
        p.end()


PEER_COLS = ["peer_ip", "peer_country", "peer_client", "col_progress", "peer_pieces", "peer_source",
             "col_down", "col_up", "peer_downloaded", "peer_uploaded", "peer_rate", "peer_init",
             "peer_proto", "peer_enc", "peer_time"]


LOG_KINDS = ("system", "network", "torrent", "tracker", "error")
LOG_STYLE = {   # soft badge colours per event type, like the site's .st-soft-*
    "system":  ("muted_subtle",   "secondary"),
    "network": ("info_subtle",    "info_text"),
    "torrent": ("success_subtle", "success_text"),
    "tracker": ("primary_subtle", "primary_text"),
    "error":   ("danger_subtle",  "danger_text"),
}


LOG_ICON = {"system": "fa6s.gear", "network": "fa6s.wifi", "torrent": "fa6s.download",
            "tracker": "fa6s.server", "error": "fa6s.triangle-exclamation"}


class LogView(QWidget):
    """Global log like BitComet's: No. / Time / Type / Message, coloured rows, filter."""
    MAX = 3000

    def __init__(self):
        super().__init__()
        self.entries: list[tuple[int, str, str, str]] = []   # (no, time, kind, text)
        self.counter = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 4)
        bar = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItem(widgets.icon("fa6s.list"), t("log_all"), "")
        for k in LOG_KINDS:
            self.filter.addItem(widgets.icon(LOG_ICON[k], LOG_STYLE[k][1]), t("lk_" + k), k)
        self.filter.currentIndexChanged.connect(lambda _: self.rebuild())
        bar.addWidget(self.filter)
        bar.addStretch()
        clear = QPushButton(t("log_clear"))
        clear.clicked.connect(self.clear)
        bar.addWidget(clear)
        lay.addLayout(bar)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels([t("log_no"), t("log_time"), t("log_type"), t("log_msg")])
        self.tbl.verticalHeader().hide()
        self.tbl.verticalHeader().setDefaultSectionSize(26)
        self.tbl.setShowGrid(False)
        self.tbl.setWordWrap(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        for c, w in ((0, 50), (1, 150), (2, 125)):
            self.tbl.setColumnWidth(c, w)
        self.tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl.customContextMenuRequested.connect(self._menu)
        self.tbl.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)   # smooth wheel, pixel units
        lay.addWidget(self.tbl, 1)

    def add(self, kind: str, text: str):
        from .details import _trim_rows
        self.counter += 1
        e = (self.counter, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), kind, text)
        self.entries.append(e)
        if len(self.entries) > self.MAX:
            del self.entries[: len(self.entries) - self.MAX]
        want = self.filter.currentData()
        if not want or want == kind:
            sb = self.tbl.verticalScrollBar()
            follow = sb.value() >= sb.maximum() - 4      # decided before the row changes the range
            self._append_row(e)
            _trim_rows(self.tbl, self.MAX, follow)
            if follow:
                self.tbl.scrollToBottom()

    def _append_row(self, e):
        no, ts, kind, text = e
        r = self.tbl.rowCount()
        self.tbl.insertRow(r)
        bg, fg = LOG_STYLE.get(kind, LOG_STYLE["system"])
        for c, v in enumerate((str(no), ts, t("lk_" + kind), text)):
            it = QTableWidgetItem(v)
            if c == 2:
                it.setForeground(QColor(C[fg]))
                it.setFont(QFont(it.font().family(), -1, QFont.DemiBold))
                it.setIcon(widgets.icon(LOG_ICON.get(kind, "fa6s.circle-info"), fg))
            if kind == "error":
                it.setBackground(QColor(C["danger_subtle"]))
            if c == 3:
                it.setToolTip(text)
            self.tbl.setItem(r, c, it)

    def rebuild(self):
        want = self.filter.currentData()
        self.tbl.setRowCount(0)
        for e in self.entries:
            if not want or want == e[2]:
                self._append_row(e)
        self.tbl.scrollToBottom()

    def clear(self):
        self.entries.clear()
        self.tbl.setRowCount(0)

    def _menu(self, pos):
        rows = sorted({i.row() for i in self.tbl.selectedItems()})
        if not rows:
            return
        m = QMenu(self)

        def copy():
            lines = ["\t".join(self.tbl.item(r, c).text() for c in range(4)) for r in rows]
            QGuiApplication.clipboard().setText("\n".join(lines))
        m.addAction(icon("fa6s.copy"), t("log_copy"), copy)
        m.exec(self.tbl.viewport().mapToGlobal(pos))


def _local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # no packet is sent; just picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return "—"


def _fmt_uptime(sec: int) -> str:
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return (f"{d}d " if d else "") + f"{h}:{m:02d}:{s:02d}"


def _country_strip(by_country: dict[str, list], total: int, top: int = 10) -> str:
    """HTML: flag + code + count for the biggest countries, then "+N more"."""
    items = sorted(by_country.items(), key=lambda kv: -kv[1][1])
    parts = []
    for code, (name, n) in items[:top]:
        path = widgets.flag_path(code)
        img = (f'<img src="{QUrl.fromLocalFile(path).toString()}" width="20" height="15" style="vertical-align:middle">'
               if path else "&#127760;")
        label = code or t("geo_unknown")
        parts.append(f'<span title="{name}">{img}&nbsp;<b>{label}</b>&nbsp;{n}</span>')
    rest = len(items) - top
    head = t("geo_summary", total, len([c for c in by_country if c]))
    tail = f" &nbsp; {t('geo_more', rest)}" if rest > 0 else ""
    return f"{head} &nbsp;&nbsp; " + " &nbsp;·&nbsp; ".join(parts) + tail


class GridTableView(QTableView):
    """Torrent list with an optional BitComet-style grid: column separators and row lines drawn
    over the whole view, also in the empty area below the last torrent."""
    grid = False
    resized = Signal()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.grid:
            return
        p = QPainter(self.viewport())
        p.setPen(QPen(QColor(C["border_soft"]), 1))
        vp = self.viewport().rect()
        hh = self.horizontalHeader()
        for v in range(hh.count()):                       # column separators, full height
            c = hh.logicalIndex(v)
            if hh.isSectionHidden(c):
                continue
            x = hh.sectionViewportPosition(c) + hh.sectionSize(c) - 1
            if 0 <= x <= vp.right():
                p.drawLine(x, 0, x, vp.bottom())
        step = self.verticalHeader().defaultSectionSize()  # empty rows below the last torrent
        n = self.model().rowCount() if self.model() else 0
        y = self.rowViewportPosition(n - 1) + self.rowHeight(n - 1) if n else 0
        y = max(y, 0)
        while y + step <= vp.bottom() + step:
            y += step
            p.drawLine(0, y - 1, vp.right(), y - 1)
        p.end()


class Toast(QFrame):
    """One in-window notification (site-style SweetAlert toast): coloured stripe, icon, title,
    text, a shrinking timer line; click or × closes it."""
    KINDS = {"success": ("fa6s.circle-check", "success"), "info": ("fa6s.circle-info", "primary"),
             "warning": ("fa6s.triangle-exclamation", "warning"), "error": ("fa6s.circle-xmark", "danger")}
    LIFE = 4500

    def __init__(self, host: "ToastHost", kind: str, title: str, text: str = "", on_click=None):
        super().__init__(host.win)
        self.host, self.on_click = host, on_click
        icon_name, tone = self.KINDS.get(kind, self.KINDS["info"])
        self.tone = tone
        self.setObjectName("toast")
        self.setStyleSheet(f"#toast {{ background: {C['body_bg']}; border: 1px solid {C['border']};"
                           f" border-left: 4px solid {C[tone]}; border-radius: 10px; }}"
                           f" #toast QLabel {{ background: transparent; border: none; }}")
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(28); sh.setOffset(0, 6); sh.setColor(QColor(0, 0, 0, 70))
        self.setGraphicsEffect(sh)
        h = QHBoxLayout(self); h.setContentsMargins(14, 10, 10, 12); h.setSpacing(12)
        ic = QLabel(); ic.setPixmap(qta.icon(icon_name, color=C[tone]).pixmap(22, 22))
        h.addWidget(ic, 0, Qt.AlignTop)
        v = QVBoxLayout(); v.setSpacing(2)
        a = QLabel(title); a.setStyleSheet(f"font-weight: 600; color: {C['emphasis']};"); a.setWordWrap(True)
        v.addWidget(a)
        if text:
            b = QLabel(text); b.setWordWrap(True); b.setStyleSheet(f"color: {C['secondary']}; font-size: 9pt;")
            v.addWidget(b)
        h.addLayout(v, 1)
        x = QToolButton(); x.setObjectName("iconBtn"); x.setIcon(qta.icon("fa6s.xmark", color=C["secondary"]))
        x.setIconSize(QSize(11, 11)); x.setFixedSize(22, 22); x.clicked.connect(self.close_now)
        h.addWidget(x, 0, Qt.AlignTop)
        self.setFixedWidth(370)
        self.setCursor(Qt.PointingHandCursor if on_click else Qt.ArrowCursor)
        self.left = self.LIFE
        self.timer = QTimer(self); self.timer.timeout.connect(self._step); self.timer.start(50)
        self.adjustSize()

    def _step(self):
        if self.underMouse():               # reading it: hold on
            return
        self.left -= 50
        if self.left <= 0:
            self.close_now()
        else:
            self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        w = int((self.width() - 16) * self.left / self.LIFE)
        p.fillRect(QRectF(8, self.height() - 4, w, 2), QColor(C[self.tone]))

    def mousePressEvent(self, e):
        if self.on_click:
            self.on_click()
        self.close_now()

    def close_now(self):
        self.timer.stop()
        self.hide()
        self.host.remove(self)
        self.deleteLater()


class ToastHost:
    """Stacks toasts in the top-right corner of the window, newest on top, at most 4."""
    def __init__(self, win: QWidget):
        self.win = win
        self.items: list[Toast] = []

    def show(self, kind: str, title: str, text: str = "", on_click=None):
        t_ = Toast(self, kind, title, text, on_click)
        self.items.insert(0, t_)
        while len(self.items) > 4:
            self.items[-1].close_now()
        t_.show()
        self.layout()

    def remove(self, t_):
        if t_ in self.items:
            self.items.remove(t_)
            self.layout()

    def layout(self):
        y = 92
        for t_ in self.items:
            t_.move(self.win.width() - t_.width() - 22, y)
            t_.raise_()
            y += t_.height() + 10


class MiniWidget(QWidget):
    """Floating always-on-top speed window (BitComet-style): drag to move, double-click opens the
    client, right-click for a menu, .torrent files / magnets / browser links can be dropped on it.
    Semi-transparent until the mouse is over it. Small graph of the last two minutes behind the numbers."""
    def __init__(self, win: "MainWindow"):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.win = win
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(196, 58)
        self.down: deque[int] = deque(maxlen=120)
        self.up: deque[int] = deque(maxlen=120)
        self._drag = None
        self._drop = False
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip(t("mini_tip"))
        self.setAcceptDrops(True)
        self.apply_opacity()

    def apply_opacity(self, hover: bool = False):
        pct = int(self.win.cfg.get("mini_opacity", 85))
        self.setWindowOpacity(1.0 if hover or self._drop else max(20, min(100, pct)) / 100)

    def push(self, down: int, up: int):
        self.down.append(down)
        self.up.append(up)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self._drop:                                   # something is being dragged over it
            p.setPen(QPen(QColor(C["primary"]), 2, Qt.DashLine))
            p.setBrush(QColor(C["primary_subtle"]))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 10, 10)
            p.drawPixmap(int(r.left() + 12), int(r.center().y() - 10),
                         qta.icon("fa6s.file-arrow-down", color=C["primary"]).pixmap(20, 20))
            f = p.font(); f.setPointSizeF(9); f.setWeight(QFont.DemiBold); p.setFont(f)
            p.setPen(QColor(C["primary"]))
            p.drawText(QRectF(r.left() + 40, r.top(), r.width() - 46, r.height()),
                       Qt.AlignVCenter | Qt.AlignLeft | Qt.TextWordWrap, t("mini_drop"))
            return
        p.setPen(QPen(QColor(C["border"]), 1))
        p.setBrush(QColor(C["body_bg"]))
        p.drawRoundedRect(r, 10, 10)
        # sparkline
        vals_d, vals_u = list(self.down), list(self.up)
        top = max(vals_d + vals_u + [32 * 1024]) * 1.1
        if len(vals_d) > 1:
            for vals, key in ((vals_d, "primary"), (vals_u, "success")):
                path = QPainterPath()
                n = len(vals)
                for i, v in enumerate(vals):
                    x = r.left() + 4 + (r.width() - 8) * (i + 120 - n) / 119
                    y = r.bottom() - 4 - (r.height() - 10) * v / top
                    path.lineTo(x, y) if i else path.moveTo(x, y)
                col = QColor(C[key]); col.setAlpha(110)
                p.setPen(QPen(col, 1.4))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
        f = p.font(); f.setPointSizeF(9.5); f.setWeight(QFont.DemiBold); p.setFont(f)
        d = vals_d[-1] if vals_d else 0
        u = vals_u[-1] if vals_u else 0
        for i, (txt, key, ic) in enumerate(((fmt_speed(d) or "0 B/s", "primary", "fa6s.arrow-down"),
                                            (fmt_speed(u) or "0 B/s", "success", "fa6s.arrow-up"))):
            y = r.top() + 7 + i * 22
            p.drawPixmap(int(r.left() + 10), int(y + 3), qta.icon(ic, color=C[key]).pixmap(12, 12))
            p.setPen(QColor(C[key]))
            p.drawText(QRectF(r.left() + 28, y, r.width() - 36, 18), Qt.AlignVCenter | Qt.AlignLeft, txt)
        if self.win.cfg.get("alt_on"):                 # turtle: alternative limits are on
            p.drawPixmap(int(r.right() - 24), int(r.top() + 6),
                         qta.icon("mdi6.tortoise", color=C["success"]).pixmap(18, 18))

    def enterEvent(self, e):
        self.apply_opacity(True)

    def leaveEvent(self, e):
        self.apply_opacity(False)

    # drag & drop of .torrent files, folders, magnets and links — same as onto the main window
    def dragEnterEvent(self, e):
        if self.win.drop_ok(e.mimeData()):
            e.acceptProposedAction()
            self._drop = True
            self.apply_opacity(True)
            self.update()

    def dragLeaveEvent(self, e):
        self._drop = False
        self.apply_opacity(False)
        self.update()

    def dropEvent(self, e):
        self._drop = False
        self.apply_opacity(False)
        self.update()
        items = self.win._mime_items(e.mimeData())
        e.acceptProposedAction()
        if items:
            QTimer.singleShot(0, lambda: self.win.add_items(items))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.win.cfg["mini_pos"] = [self.x(), self.y()]
            config.save(self.win.cfg)

    def mouseDoubleClickEvent(self, e):
        self.win.show_normal()

    def _set_opacity(self, pct: int):
        self.win.cfg["mini_opacity"] = pct
        config.save(self.win.cfg)
        self.apply_opacity(self.underMouse())

    def contextMenuEvent(self, e):
        w = self.win
        m = QMenu(self)
        m.addAction(icon("fa6s.window-maximize"), t("show"), w.show_normal)
        m.addAction(icon("fa6s.plus"), t("add_torrent"), w.add_torrent_dialog)
        m.addAction(icon("fa6s.magnet", "ic_magnet"), t("addr_title") + "…", w.add_magnet_dialog)
        m.addSeparator()
        a = m.addAction(icon("mdi6.tortoise", "success"), t("alt_menu"))
        a.setCheckable(True)
        a.setChecked(bool(w.cfg.get("alt_on")))
        a.toggled.connect(w.set_alt)
        m.addAction(icon("fa6s.stop", "danger"), t("tray_pause_all"), lambda: w._all(w.engine.stop))
        m.addAction(icon("fa6s.play", "success"), t("tray_resume_all"), lambda: w._all(w.engine.resume))
        m.addSeparator()
        op = m.addMenu(icon("fa6s.droplet"), t("mini_opacity"))
        cur = int(w.cfg.get("mini_opacity", 85))
        for pct in (100, 85, 70, 55, 40):
            act = op.addAction(f"{pct} %")
            act.setCheckable(True)
            act.setChecked(pct == cur)
            act.triggered.connect(lambda _=False, v=pct: self._set_opacity(v))
        m.addAction(icon("fa6s.eye-slash"), t("mini_hide"), lambda: w.set_mini(False))
        m.exec(e.globalPos())


class StatsView(QTableWidget):
    """Global statistics like BitComet's Statistics tab, grouped Item / Value rows."""
    def __init__(self):
        super().__init__(0, 2)
        self.setHorizontalHeaderLabels([t("stat_item"), t("stat_value")])
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(28)
        self.setShowGrid(False)
        self.setFocusPolicy(Qt.NoFocus)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        hh = self.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        self.setColumnWidth(0, 300)
        self.setIconSize(QSize(20, 15))            # country flags are 4:3
        self.firewall: bool | None = None
        self._fw_checked = False
        try:
            import psutil
            self.proc = psutil.Process()
            self.proc.cpu_percent(None)          # prime the CPU counter
        except Exception:
            self.proc = None

    @property
    def SECTION_ICONS(self):
        return {t("sg_general"): ("fa6s.circle-info", "primary"), t("sg_network"): ("fa6s.network-wired", "info"),
                t("sg_speed"): ("fa6s.gauge-high", "orange"), t("sg_system"): ("fa6s.microchip", "purple"),
                t("sg_totals"): ("fa6s.square-poll-vertical", "success"),
                t("sg_trackers"): ("fa6s.server", "info"),
                t("sg_countries"): ("fa6s.earth-europe", "info")}

    def set_rows(self, rows: list[tuple[str, str] | str]):
        """str = section header, (label, value) = item row."""
        if self.rowCount() != len(rows):
            self.setRowCount(len(rows))
            self.clearSpans()
        for i, r in enumerate(rows):
            if isinstance(r, str):
                if self.columnSpan(i, 0) != 2:
                    self.setSpan(i, 0, 1, 2)
                it = self._cell(i, 0)
                it.setText(r)
                it.setIcon(widgets.icon(*self.SECTION_ICONS.get(r, ("fa6s.circle-info", "primary"))))
                f = QFont(theme.TITLE_FONT, 11); f.setWeight(QFont.DemiBold)
                it.setFont(f)
                it.setForeground(QColor(C["emphasis"]))
                it.setBackground(QColor(C["tertiary_bg"]))
            else:
                if self.columnSpan(i, 0) != 1:
                    self.setSpan(i, 0, 1, 1)
                for c, v in enumerate(r[:2]):
                    it = self._cell(i, c)
                    it.setText("    " + v if c == 0 else v)
                    it.setForeground(QColor(C["secondary"] if c == 0 else C["body"]))
                    it.setFont(QFont())
                    it.setBackground(QColor(0, 0, 0, 0))
                    if c == 0:
                        it.setIcon((widgets.flag_icon(r[2]) or QIcon()) if len(r) > 2 else QIcon())

    def _country_rows(self, win) -> list:
        """Peers of all torrents by country (top 15), refreshed every 5 s."""
        import time as _t
        if win.geo is None or win.geo.status != "ready":
            return []
        if _t.time() - getattr(self, "_geo_at", 0) > 5:
            self._geo_at = _t.time()
            counts: dict[str, list] = {}
            for key in list(win.engine.handles):
                for p in win.engine.peers(key):
                    code, name = win.geo.lookup(p["host"])
                    ent = counts.setdefault(code, [name, 0, 0, 0])
                    ent[1] += 1
                    ent[2] += p["down"]
                    ent[3] += p["up"]
            self._geo_rows = sorted(counts.items(), key=lambda kv: -kv[1][1])[:15]
        rows = getattr(self, "_geo_rows", [])
        if not rows:
            return []
        return [t("sg_countries")] + [
            (f"{name or t('geo_unknown')} ({code})" if code else t("geo_unknown"),
             t("st_country_v", n, fmt_size(d) + "/s", fmt_size(u) + "/s"), code)
            for code, (name, n, d, u) in rows]

    def _cell(self, r: int, c: int) -> QTableWidgetItem:
        it = self.item(r, c)
        if it is None:
            it = QTableWidgetItem()
            self.setItem(r, c, it)
        return it

    @staticmethod
    def _geo_text(win) -> str:
        g = win.geo
        if g is None:
            return t("pm_off")
        if g.status == "ready":
            return t("geo_ready")
        if g.status.startswith("error:"):
            return t("geo_error", g.status[6:][:80])
        return t("geo_loading")

    def refresh(self, win: "MainWindow"):
        eng, cfg = win.engine, win.cfg
        st = eng.stats()
        rows = win.model.rows
        active = sum(1 for r in rows if r.state in ("downloading", "seeding", "metadata", "checking", "tracker_error"))
        if not self._fw_checked and winint.IS_WIN:
            self._fw_checked = True
            self.firewall = winint.firewall_allowed()

        def limit(kib):
            return t("st_limit", fmt_size(kib * 1024) + "/s") if kib else t("st_nolimit")

        pm = st["portmap"]
        if not cfg.get("upnp", True):
            pm_text = t("pm_off")
        elif not pm:
            pm_text = t("pm_wait")
        else:
            pm_text = ", ".join(t("pm_ok", k, v.split(":", 1)[1]) if v.startswith("ok:") else t("pm_err", k)
                                for k, v in sorted(pm.items()))
        fw = {True: t("fw_ok"), False: t("fw_no"), None: t("fw_unknown")}[self.firewall]
        sched_on = win._sched_state
        if cfg.get("sched_enabled"):
            sched = t("st_sched_on" if sched_on else "st_sched_idle", cfg.get("sched_from"), cfg.get("sched_to"))
        else:
            sched = t("pm_off")
        dl_lim, ul_lim = win.effective_limits()

        cpu = mem = "—"
        if self.proc is not None:
            try:
                cpu = t("st_cpu_v", f"{self.proc.cpu_percent(None) / max(1, os.cpu_count() or 1):.1f}", os.cpu_count())
                mem = fmt_size(self.proc.memory_info().rss)
            except Exception:
                pass
        free = free_space(cfg.get("save_path", ""))
        all_dl, all_ul = st["all_down"], st["all_up"]
        ratio = (all_ul / all_dl) if all_dl else 0.0
        import libtorrent as lt

        self.set_rows([
            t("sg_general"),
            (t("st_version"), f"{APP_TITLE} {VERSION} · libtorrent {lt.__version__} · Python {platform.python_version()}"),
            (t("st_uptime"), _fmt_uptime(st["uptime"])),
            (t("st_tasks"), t("st_tasks_v", len(rows), active)),
            (t("st_cfg"), config.data_dir()),
            t("sg_network"),
            (t("st_lan"), _local_ip()),
            (t("st_wan"), st["wan_ip"] or t("st_wan_wait")),
            (t("st_port"), {"open": t("port_open", st["port"]), "closed": t("port_closed", st["port"])}
                           .get(eng.port_state(), t("st_port_wait", st["port"]))),
            (t("st_upnp"), pm_text),
            (t("st_firewall"), fw),
            (t("st_iface"), (cfg.get("bind_interface") + (f" ({eng.bound_ip})" if eng.bind_ok else " — " + t("meta_vpn_down", "").strip(" —")))
                            if cfg.get("bind_interface") else t("iface_any")),
            (t("st_enc"), t("enc_" + cfg.get("encryption", "prefer"))),
            (t("st_ipf"), t("st_ipf_v", eng.ip_filter_rules) if cfg.get("ip_filter") else t("pm_off")),
            (t("st_geo"), self._geo_text(win)),
            (t("st_dht"), str(st["dht_nodes"]) if cfg.get("dht") else t("meta_dht_off")),
            (t("st_conns"), str(st["peers"])),
            t("sg_speed"),
            (t("st_down"), f"{fmt_size(st['down_rate'])}/s  ·  {limit(dl_lim)}"),
            (t("st_up"), f"{fmt_size(st['up_rate'])}/s  ·  {limit(ul_lim)}"),
            (t("st_sched"), sched),
            t("sg_system"),
            (t("st_os"), f"{platform.system()} {platform.release()} ({platform.version()}, {platform.machine()})"),
            (t("st_cpu"), cpu),
            (t("st_mem"), mem),
            (t("st_disk"), fmt_size(free) if free is not None else "—"),
            t("sg_totals"),
            (t("st_all_down"), f"{fmt_size(all_dl)}  {t('st_session', fmt_size(st['session_down']))}"),
            (t("st_all_up"), f"{fmt_size(all_ul)}  {t('st_session', fmt_size(st['session_up']))}"),
            (t("st_ratio"), f"{ratio:.3f}"),
            (t("st_all_uptime"), t("st_all_uptime_v", _fmt_uptime(st["all_uptime"]), st["sessions"])),
            (t("st_completed_n"), f"{st['added']} / {st['completed']}"),
            (t("st_peaks"), f"↓ {fmt_size(st['peak_down'])}/s   ↑ {fmt_size(st['peak_up'])}/s"),
            (t("st_wasted"), f"{fmt_size(st['wasted'])}  {t('st_session', fmt_size(st['session_wasted']))}"),
            t("sg_trackers"),
            *[(f"{host}  ({n})", t("st_tracker_v", fmt_size(up), fmt_size(down),
                                     f"{up / down:.2f}" if down else ("∞" if up else "—")))
              for host, up, down, n in eng.tracker_totals()],
            *self._country_rows(win),
        ])


# ============================================================
#  Dialogs
# ============================================================

def _section(text: str, icon_name: str | None = None, color: str = "primary") -> QLabel:
    """Section title in Oswald; with an icon it becomes an HTML label with the icon inline."""
    lab = QLabel()
    if theme.current_style == "material":          # Flud+: teal bold sub-section heading, no icon
        lab.setStyleSheet(f'font-size: 10.5pt; font-weight: 700; color:{C["primary"]}; padding-top: 14px;')
        lab.setText(text)
        return lab
    lab.setStyleSheet(f'font-family:"{theme.TITLE_FONT}"; font-size: 12.5pt; font-weight: 600; '
                      f'color:{C["emphasis"]}; padding-top: 8px;')
    if icon_name:
        import base64
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.WriteOnly)
        widgets.icon(icon_name, color).pixmap(18, 18).save(buf, "PNG")
        b64 = base64.b64encode(bytes(ba)).decode()
        lab.setTextFormat(Qt.RichText)
        lab.setText(f'<img src="data:image/png;base64,{b64}" width="18" height="18" '
                    f'style="vertical-align:middle">&nbsp;&nbsp;{text}')
    else:
        lab.setText(text)
    return lab


def _blue_card(title: str, icon_name: str | None = None) -> tuple[QFrame, QFormLayout]:
    """A card with a blue header bar (like the site's "card-header bg-primary"); returns the card
    and the form layout of its body (labels above the fields)."""
    card = QFrame()
    card.setObjectName("bcard")
    card.setStyleSheet(
        f"QFrame#bcard {{ background: {C['body_bg']}; border: 1px solid {C['border']}; border-radius: 10px; }}"
        f"QFrame#bcardHead {{ border: none; border-top-left-radius: 9px; border-top-right-radius: 9px;"
        f" background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {C['primary']}, stop:1 {C['primary_hover']}); }}"
        f"QFrame#bcardHead QLabel {{ background: transparent; border: none; color: #ffffff; }}"
        f"QLabel#bcardTitle {{ font-family: \"{theme.TITLE_FONT}\"; font-size: 11pt; font-weight: 600; }}"
        f"QWidget#bcardBody {{ background: transparent; border: none; }}")
    v = QVBoxLayout(card)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    head = QFrame()
    head.setObjectName("bcardHead")
    hl = QHBoxLayout(head)
    hl.setContentsMargins(12, 7, 12, 7)
    hl.setSpacing(8)
    if icon_name:
        ic = QLabel()
        ic.setPixmap(widgets.icon(icon_name, "#ffffff").pixmap(15, 15))
        hl.addWidget(ic)
    lab = QLabel(title)
    lab.setObjectName("bcardTitle")
    hl.addWidget(lab, 1)
    v.addWidget(head)
    body = QWidget()
    body.setObjectName("bcardBody")
    form = QFormLayout(body)
    form.setContentsMargins(14, 10, 14, 12)
    form.setRowWrapPolicy(QFormLayout.WrapAllRows)
    form.setVerticalSpacing(6)
    v.addWidget(body)
    return card, form


def _blue_banner(title: str, subtitle: str, icon_name: str) -> QFrame:
    """Blue band at the top of a dialog: a big icon, the title and a line of explanation."""
    band = QFrame()
    band.setObjectName("bband")
    band.setStyleSheet(
        f"QFrame#bband {{ border: none; border-radius: 12px;"
        f" background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {C['primary']}, stop:1 {C['purple']}); }}"
        f"QFrame#bband QLabel {{ background: transparent; border: none; color: #ffffff; }}"
        f"QLabel#bbandTitle {{ font-family: \"{theme.TITLE_FONT}\"; font-size: 15pt; font-weight: 600; }}"
        f"QLabel#bbandIcon {{ background: rgba(255,255,255,46); border-radius: 10px; }}")
    hl = QHBoxLayout(band)
    hl.setContentsMargins(14, 12, 16, 12)
    hl.setSpacing(12)
    ic = QLabel()
    ic.setObjectName("bbandIcon")
    ic.setFixedSize(44, 44)
    ic.setAlignment(Qt.AlignCenter)
    ic.setPixmap(widgets.icon(icon_name, "#ffffff").pixmap(22, 22))
    hl.addWidget(ic)
    col = QVBoxLayout()
    col.setSpacing(0)
    tl = QLabel(title); tl.setObjectName("bbandTitle")
    sl = QLabel(subtitle); sl.setWordWrap(True)
    sl.setStyleSheet("color: rgba(255,255,255,215);")
    col.addWidget(tl)
    col.addWidget(sl)
    hl.addLayout(col, 1)
    return band


def _theme_title_bar(w: QWidget) -> None:
    winint.set_title_bar(int(w.winId()), theme.current_name == "dark", C["page_bg"], C["emphasis"])


class SettingsDialog(QDialog):
    """Settings laid out like BitComet's: section tree on the left, one page per section,
    OK / Cancel / Apply."""
    def __init__(self, cfg: dict, parent=None, on_apply=None):
        super().__init__(parent)
        _theme_title_bar(self)
        self.setWindowTitle(t("settings"))
        self.setWindowIcon(app_icon())
        self.cfg = dict(cfg)
        self.on_apply = on_apply
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(1060, int(scr.width() * 0.9)), min(760, int(scr.height() * 0.85)))
        self.setMinimumSize(820, 560)
        from PySide6.QtWidgets import QPlainTextEdit
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        body = QHBoxLayout()
        body.setSpacing(10)
        self.nav = QTreeWidget()
        self.nav.setHeaderHidden(True)
        self.nav.setFixedWidth(250)
        self.nav.setIconSize(QSize(16, 16))
        self.nav.setUniformRowHeights(True)
        self.nav.setIndentation(16)
        self._mat = theme.current_style == "material"
        if self._mat:                          # Flud+: flat list of sections with round blue badges
            self.nav.setObjectName("settingsNav")
            self.nav.setIndentation(0)
            self.nav.setRootIsDecorated(False)
            self.nav.setItemsExpandable(False)
            self.nav.setIconSize(QSize(18, 18))
            self.nav.setMouseTracking(True)
            self.nav.setItemDelegate(SettingsNavDelegate(self.nav))
            self.nav.setFixedWidth(270)
        self.stack = QStackedWidget()
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)
        self._items: dict[str, QTreeWidgetItem] = {}
        self._forms: list[QFormLayout] = []

        def page(key, ic, color, parent_key=None):
            """New page: tree item + scrollable form with a title. Returns its QFormLayout."""
            w = QWidget(); w.setObjectName("page")
            form = QFormLayout(w)
            form.setContentsMargins(18, 8, 18, 12)
            form.setVerticalSpacing(9)
            form.setHorizontalSpacing(14)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            title = _section(t(key), ic, color)
            if self._mat:
                title.setStyleSheet(f'font-size: 17pt; font-weight: 500; color:{C["emphasis"]}; padding: 6px 0 4px 0;')
            else:
                title.setStyleSheet(title.styleSheet() + "font-size: 15pt; padding-bottom: 6px;")
            form.addRow(title)
            self._forms.append(form)
            sc = QScrollArea(); sc.setWidgetResizable(True); sc.setFrameShape(QFrame.NoFrame)
            sc.setWidget(w)
            idx = self.stack.addWidget(sc)
            par = self._items.get(parent_key)
            it = QTreeWidgetItem(par if par is not None else self.nav, [t(key)])
            it.setIcon(0, widgets.icon(ic, "primary_text" if self._mat else color))
            it.setData(0, Qt.UserRole, idx)
            self._items[key] = it
            return form

        def spin(val, lo, hi, suffix="", zero=""):
            sb = QSpinBox()
            sb.setRange(lo, hi)
            sb.setValue(int(val))
            if suffix:
                sb.setSuffix(suffix)
            if zero:
                sb.setSpecialValueText(zero)
            return sb

        def note(text):
            lab = QLabel(text); lab.setObjectName("meta"); lab.setWordWrap(True)
            return lab

        from .dialogs import CategoriesEditor, TrackerRulesEditor, folder_row
        from .netx import interfaces
        kib = " KiB/s"

        # ── Connection ────────────────────────────────────────
        form = page("sp_conn", "fa6s.globe", "info")
        form.addRow(_section(t("sp_general"), None))
        self.dl = spin(cfg["dl_limit"], 0, 10_000_000, kib, t("unlimited"))
        self.ul = spin(cfg["ul_limit"], 0, 10_000_000, kib, t("unlimited"))
        form.addRow(t("set_dl_limit"), self.dl)
        form.addRow(t("set_ul_limit"), self.ul)
        form.addRow(note(t("sp_ul_warn")))
        form.addRow(_section(t("sp_alt"), None))
        self.alt_dl = spin(cfg.get("alt_dl", 1024), 0, 10_000_000, kib, t("unlimited"))
        self.alt_ul = spin(cfg.get("alt_ul", 256), 0, 10_000_000, kib, t("unlimited"))
        form.addRow(t("set_dl_limit"), self.alt_dl)
        form.addRow(t("set_ul_limit"), self.alt_ul)
        form.addRow(note(t("sp_alt_hint")))
        form.addRow(_section(t("sp_port"), None))
        self.port = spin(cfg["port"], 1024, 65535)
        prow = QHBoxLayout()
        prow.addWidget(self.port)
        rb = QPushButton(icon("fa6s.shuffle"), t("sp_random_port"))
        rb.clicked.connect(lambda: __import__("random") and self.port.setValue(__import__("random").randint(20000, 60000)))
        prow.addWidget(rb)
        prow.addStretch()
        form.addRow(t("set_port"), prow)
        self.random_port = QCheckBox(t("sp_random_start")); self.random_port.setChecked(cfg.get("random_port", False))
        form.addRow(self.random_port)
        if parent is not None and hasattr(parent, "check_port"):
            crow = QHBoxLayout()
            cb = QPushButton(icon("fa6s.tower-broadcast", "primary"), t("port_check"))
            self.port_res = note("")
            self.port_res.setTextFormat(Qt.RichText)
            crow.addWidget(cb)
            crow.addWidget(self.port_res, 1)
            form.addRow(crow)

            def show(res, lab=self.port_res):
                ok = res.get("open")
                col = C["success"] if ok else C["danger"] if ok is False else C["warning"]
                lab.setText(f'<span style="color:{col}">{html.escape(parent.port_text(res))}</span>')
                cb.setEnabled(True)

            def check():
                cb.setEnabled(False)
                self.port_res.setText(t("port_checking", parent.engine.ses.listen_port()))
                parent.check_port(show)
            cb.clicked.connect(check)
        form.addRow(_section(t("sp_forward"), None))
        self.upnp = QCheckBox(t("set_upnp")); self.upnp.setChecked(cfg["upnp"])
        form.addRow(self.upnp)

        # ── Connection → Proxy
        form = page("sp_proxy", "fa6s.user-secret", "secondary", "sp_conn")
        self.px_type = QComboBox()
        for k in ("none", "socks5", "socks4", "http"):
            self.px_type.addItem(t("px_" + k), k)
        self.px_type.setCurrentIndex(max(0, self.px_type.findData(cfg.get("proxy_type", "none"))))
        form.addRow(t("px_type"), self.px_type)
        self.px_host = QLineEdit(cfg.get("proxy_host", "")); self.px_host.setPlaceholderText("127.0.0.1")
        self.px_port = spin(cfg.get("proxy_port", 1080), 1, 65535)
        form.addRow(t("px_host"), self.px_host)
        form.addRow(t("px_port"), self.px_port)
        self.px_peers = QCheckBox(t("px_peers")); self.px_peers.setChecked(cfg.get("proxy_peers", True))
        self.px_dns = QCheckBox(t("px_dns")); self.px_dns.setChecked(cfg.get("proxy_hostnames", True))
        form.addRow(self.px_peers)
        form.addRow(self.px_dns)
        form.addRow(_section(t("px_auth_sec"), None))
        self.px_auth = QCheckBox(t("px_auth")); self.px_auth.setChecked(cfg.get("proxy_auth", False))
        self.px_user = QLineEdit(cfg.get("proxy_user", ""))
        self.px_pass = QLineEdit(cfg.get("proxy_pass", "")); self.px_pass.setEchoMode(QLineEdit.Password)
        form.addRow(self.px_auth)
        form.addRow(t("px_user"), self.px_user)
        form.addRow(t("px_pass"), self.px_pass)
        form.addRow(note(t("px_hint")))

        def px_state():
            on = self.px_type.currentData() != "none"
            for w in (self.px_host, self.px_port, self.px_peers, self.px_dns, self.px_auth):
                w.setEnabled(on)
            auth = on and self.px_auth.isChecked() and self.px_type.currentData() != "socks4"
            self.px_user.setEnabled(auth)
            self.px_pass.setEnabled(auth)
        self.px_type.currentIndexChanged.connect(px_state)
        self.px_auth.toggled.connect(px_state)
        px_state()

        # ── Connection → Network / VPN
        form = page("sp_net", "fa6s.shield-halved", "success", "sp_conn")
        self.iface = QComboBox()
        self.iface.addItem(t("iface_any"), "")
        names = [n for n, _ in interfaces()]
        for n, ip in interfaces():
            self.iface.addItem(f"{n}  ({ip})", n)
        cur = cfg.get("bind_interface", "")
        if cur and cur not in names:
            self.iface.addItem(t("iface_missing", cur), cur)
        self.iface.setCurrentIndex(max(0, self.iface.findData(cur)))
        form.addRow(t("set_iface"), self.iface)
        form.addRow(note(t("iface_hint")))
        self.geoip = QCheckBox(t("set_geoip")); self.geoip.setChecked(cfg.get("geoip", True))
        form.addRow(self.geoip)

        # ── Folders
        form = page("sp_folders", "fa6s.folder-open", "warning")
        self.path = QLineEdit(cfg["save_path"])
        browse = QPushButton("…"); browse.setFixedWidth(46); browse.setToolTip(t("set_browse"))
        browse.clicked.connect(self._browse)
        row = QHBoxLayout(); row.addWidget(self.path); row.addWidget(browse)
        form.addRow(t("set_save_path"), row)
        mrow, self.move_done = folder_row(self, cfg.get("move_done_dir", ""))
        form.addRow(t("set_move_done"), mrow)
        self.move_bycat = QCheckBox(t("set_move_bycat"))
        self.move_bycat.setChecked(cfg.get("move_done_by_category", True))
        form.addRow(self.move_bycat)
        self.inc_ext = QCheckBox(t("set_inc_ext")); self.inc_ext.setChecked(cfg.get("incomplete_ext", False))
        form.addRow(self.inc_ext)
        form.addRow(note(t("set_inc_ext_note")))
        form.addRow(_section(t("sp_export"), None))
        erow, self.export_dir = folder_row(self, cfg.get("export_dir", ""))
        form.addRow(t("set_export"), erow)
        edrow, self.export_done = folder_row(self, cfg.get("export_done_dir", ""))
        form.addRow(t("set_export_done"), edrow)
        self.export_drop = QCheckBox(t("set_export_drop"))
        self.export_drop.setChecked(cfg.get("export_drop", True))
        orph = QPushButton(icon("fa6s.broom", "warning"), t("oc_btn"))
        orph.clicked.connect(self._orphan_copies)
        drow = QHBoxLayout()
        drow.addWidget(self.export_drop)
        drow.addStretch()
        drow.addWidget(orph)
        form.addRow(drow)
        form.addRow(note(t("set_export_hint")))
        form.addRow(_section(t("sp_watch"), None))
        wrow, self.watch = folder_row(self, cfg.get("watch_dir", ""))
        form.addRow(t("set_watch"), wrow)
        self.watch_cat = QComboBox()
        self.watch_cat.addItem(t("cat_none"), "")
        for c in cfg.get("categories", []):
            self.watch_cat.addItem(c["name"], c["name"])
        self.watch_cat.setCurrentIndex(max(0, self.watch_cat.findData(cfg.get("watch_category", ""))))
        form.addRow(t("set_watch_cat"), self.watch_cat)
        if config.is_portable():
            form.addRow(note(t("set_portable", config.data_dir())))

        # ── Folders → Categories
        form = page("set_grp_cats", "fa6s.tags", "purple", "sp_folders")
        self.cats = CategoriesEditor(cfg.get("categories", []))
        form.addRow(self.cats)

        # ── Folders → Rules
        form = page("ru_page", "fa6s.shuffle", "success", "sp_folders")
        from .dialogs import AddRulesEditor
        form.addRow(note(t("ru_hint")))
        self.add_rules = AddRulesEditor(cfg.get("add_rules", []), lambda: [c["name"] for c in self.cats.categories()])
        form.addRow(self.add_rules)

        # ── Tasks
        form = page("sp_tasks", "fa6s.list-check", "primary")
        form.addRow(_section(t("sp_adding"), None))
        self.show_add = QCheckBox(t("set_show_add")); self.show_add.setChecked(cfg.get("show_add_dialog", True))
        self.add_sub = QCheckBox(t("ad_subfolder")); self.add_sub.setChecked(cfg.get("add_subfolder", False))
        self.del_torrent = QCheckBox(t("sp_del_torrent")); self.del_torrent.setChecked(cfg.get("delete_torrent_file", False))
        self.to_trash = QCheckBox(t("set_to_trash")); self.to_trash.setChecked(cfg.get("delete_to_trash", True))
        self.to_trash.setToolTip(t("set_to_trash_tip"))
        self.cross = QCheckBox(t("set_cross")); self.cross.setChecked(cfg.get("cross_seed", True))
        self.seq_dl = QCheckBox(t("ad_sequential")); self.seq_dl.setChecked(cfg.get("sequential_download", False))
        self.first_last = QCheckBox(t("ad_first_last")); self.first_last.setChecked(cfg.get("first_last_first", False))
        self.new_top = QCheckBox(t("set_new_on_top")); self.new_top.setChecked(cfg.get("new_on_top", False))
        self.ann_all = QCheckBox(t("set_announce_all")); self.ann_all.setChecked(cfg.get("announce_all", True))
        for w in (self.show_add, self.add_sub, self.del_torrent, self.to_trash, self.cross, self.seq_dl, self.first_last,
                  self.new_top, self.ann_all):
            form.addRow(w)
        form.addRow(_section(t("sp_done"), None))
        self.toasts = None
        if winint.IS_WIN:
            self.toasts = QCheckBox(t("set_toasts")); self.toasts.setChecked(cfg.get("toasts", True))
            form.addRow(self.toasts)
        self.done_open = QCheckBox(t("set_done_open")); self.done_open.setChecked(cfg.get("done_open_folder", False))
        form.addRow(self.done_open)
        self.done_conv = QCheckBox(t("set_done_convert")); self.done_conv.setChecked(cfg.get("done_convert", False))
        self.done_conv.setToolTip(t("set_done_convert_tip"))
        form.addRow(self.done_conv)
        self.done_cmd = QLineEdit(cfg.get("done_cmd", ""))
        self.done_cmd.setPlaceholderText('"C:\\Program Files\\Windows Defender\\MpCmdRun.exe" -Scan -ScanType 3 -File "%F"')
        form.addRow(t("set_done_cmd"), self.done_cmd)
        form.addRow(note(t("set_done_hint")))
        form.addRow(_section(t("sp_queue"), None))
        self.act_dl = spin(cfg["active_downloads"], 1, 100)
        self.act_seed = spin(cfg["active_seeds"], 1, 1000)
        form.addRow(t("set_active_dl"), self.act_dl)
        form.addRow(t("set_active_seed"), self.act_seed)
        form.addRow(_section(t("sp_conn_limits"), None))
        self.max_conn = spin(cfg.get("max_connections", 200), 0, 65535)
        self.conn_pt = spin(cfg.get("conn_per_torrent", 0), 0, 65535)
        self.up_slots = spin(cfg.get("upload_slots", 8), 0, 1000)
        self.slots_pt = spin(cfg.get("slots_per_torrent", 0), 0, 1000)
        for w in (self.max_conn, self.conn_pt, self.up_slots, self.slots_pt):
            w.setSpecialValueText(t("set_nolimit"))
        form.addRow(t("set_max_conn"), self.max_conn)
        form.addRow(t("set_conn_pt"), self.conn_pt)
        form.addRow(t("set_up_slots"), self.up_slots)
        form.addRow(t("set_slots_pt"), self.slots_pt)
        weak = QPushButton(icon("fa6s.wifi", "warning"), t("set_weak_router"))
        weak.clicked.connect(lambda: (self.max_conn.setValue(100), self.conn_pt.setValue(30),
                                      self.up_slots.setValue(8), self.slots_pt.setValue(4)))
        form.addRow("", weak)
        form.addRow(note(t("set_conn_hint")))

        # ── Tasks → BitTorrent
        form = page("sp_bt", "fa6s.magnet", "danger", "sp_tasks")
        form.addRow(_section(t("sp_transfer"), None))
        self.dht = QCheckBox(t("sp_dht")); self.dht.setChecked(cfg["dht"])
        self.lsd = QCheckBox(t("sp_lsd")); self.lsd.setChecked(cfg.get("lsd", True))
        form.addRow(self.dht)
        form.addRow(self.lsd)
        form.addRow(note(t("sp_private_note")))
        self.enc = QComboBox()
        for k in ("prefer", "require", "disable"):
            self.enc.addItem(t("enc_" + k), k)
        self.enc.setCurrentIndex(max(0, self.enc.findData(cfg.get("encryption", "prefer"))))
        form.addRow(t("set_enc"), self.enc)
        self.utp = QComboBox()
        self.utp.addItem(t("sp_utp_on"), True)
        self.utp.addItem(t("sp_utp_off"), False)
        self.utp.setCurrentIndex(0 if cfg.get("utp", True) else 1)
        form.addRow(t("sp_utp"), self.utp)
        form.addRow(_section(t("set_grp_seed"), None))
        self.stop_ratio = QDoubleSpinBox(); self.stop_ratio.setRange(0, 1000); self.stop_ratio.setSingleStep(0.1)
        self.stop_ratio.setValue(float(cfg.get("stop_ratio", 0)))
        self.stop_ratio.setSpecialValueText(t("pm_off"))
        self.stop_hours = spin(cfg.get("stop_hours", 0), 0, 100_000, " h", t("pm_off"))
        form.addRow(t("pr_ratio"), self.stop_ratio)
        form.addRow(t("pr_hours"), self.stop_hours)
        form.addRow(note(t("pr_hint")))

        # ── Tasks → BitTorrent → Trackers
        form = page("set_grp_trackers", "fa6s.server", "info", "sp_bt")
        hosts = sorted({r.tracker_host for r in parent.model.rows}) if parent is not None else []
        self.tr_rules = TrackerRulesEditor(cfg.get("tracker_rules", {}), hosts)
        form.addRow(self.tr_rules)
        form.addRow(note(t("tr_rules_hint")))
        form.addRow(_section(t("sp_auto_trk"), None))
        self.auto_trk_on = QCheckBox(t("sp_auto_trk_on")); self.auto_trk_on.setChecked(cfg.get("auto_trackers_on", False))
        form.addRow(self.auto_trk_on)
        self.auto_trk = QPlainTextEdit(cfg.get("auto_trackers", ""))
        self.auto_trk.setPlaceholderText("udp://tracker.example.org:6969/announce")
        self.auto_trk.setMinimumHeight(120)
        form.addRow(self.auto_trk)
        form.addRow(note(t("sp_auto_trk_hint")))
        self.auto_trk_on.toggled.connect(self.auto_trk.setEnabled)
        self.auto_trk.setEnabled(self.auto_trk_on.isChecked())

        # ── Tasks → BitTorrent → IP filter
        form = page("sp_ipf", "fa6s.filter", "success", "sp_bt")
        irow, self.ipf = folder_row(self, cfg.get("ip_filter", ""))
        irow.itemAt(1).widget().clicked.disconnect()          # pick a file, not a folder
        irow.itemAt(1).widget().clicked.connect(self._pick_ipf)
        self.ipf.setPlaceholderText("https://… / C:\\ipfilter.dat")
        form.addRow(t("set_ipfilter"), irow)
        form.addRow(note(t("sp_ipf_hint")))

        # ── Tasks → BitTorrent → Client filter
        form = page("sp_clientf", "fa6s.user-shield", "danger", "sp_bt")
        self.ban_bad = QCheckBox(t("set_ban_bad")); self.ban_bad.setChecked(cfg.get("ban_bad_peers", True))
        form.addRow(self.ban_bad)
        self._engine = parent.engine if parent is not None else None
        nb = len(self._engine.bans) if self._engine else 0
        self.unban = QPushButton(icon("fa6s.broom"), t("set_unban", nb))
        self.unban.setEnabled(nb > 0)
        self.unban.clicked.connect(self._clear_bans)
        blist = QPushButton(icon("fa6s.list"), t("bans_list"))
        blist.setEnabled(parent is not None)
        blist.clicked.connect(lambda: (parent.bans_dialog(), self.unban.setText(t("set_unban", len(self._engine.bans))),
                                       self.unban.setEnabled(bool(self._engine.bans))))
        brow = QHBoxLayout(); brow.addWidget(blist); brow.addWidget(self.unban); brow.addStretch()
        form.addRow(brow)
        form.addRow(note(t("sp_clientf_hint")))

        # ── Integration
        form = page("sp_rss", "fa6s.rss", "orange")
        self.rss_on = QCheckBox(t("rss_set_on")); self.rss_on.setChecked(bool(cfg.get("rss_enabled", False)))
        form.addRow(self.rss_on)
        self.rss_min = QSpinBox(); self.rss_min.setRange(5, 1440); self.rss_min.setSuffix(" " + t("rss_min"))
        self.rss_min.setValue(int(cfg.get("rss_interval", 30)))
        form.addRow(t("rss_interval"), self.rss_min)
        rb = QPushButton(icon("fa6s.rss", "orange"), " " + t("rss_open")); rb.setAutoDefault(False)
        rb.clicked.connect(lambda: rss.RssDialog(self.parent()).exec())
        form.addRow("", rb)
        rn = QLabel(t("rss_set_note")); rn.setObjectName("meta"); rn.setWordWrap(True)
        form.addRow(rn)

        form = page("sp_integ", "fa6s.puzzle-piece", "orange")
        self.autostart = None
        if winint.IS_WIN:
            self.autostart = QCheckBox(t("set_autostart"))
            self.autostart.setChecked(winint.autostart_enabled())
            form.addRow(self.autostart)
            self.assoc_btn = QPushButton(t("set_assoc_btn"))
            self.assoc_btn.clicked.connect(self._assoc)
            if not winint.exe_path():
                self.assoc_btn.setEnabled(False)
                self.assoc_btn.setToolTip(t("assoc_portable"))
            elif winint.is_default_handler():
                self.assoc_btn.setText(t("assoc_default"))
            form.addRow(t("set_assoc"), self.assoc_btn)
        else:
            form.addRow(note(t("sp_win_only")))
        form.addRow(_section(t("sp_updates"), None))
        urow = QHBoxLayout()
        self.upd = QCheckBox(t("set_updates")); self.upd.setChecked(cfg.get("check_updates", True))
        urow.addWidget(self.upd, 1)
        ub = QPushButton(icon("fa6s.rotate"), t("upd_check_now"))
        ub.clicked.connect(lambda: parent.check_updates(manual=True) if parent is not None else None)
        urow.addWidget(ub)
        form.addRow(urow)

        # ── View
        form = page("sp_view", "fa6s.palette", "pink")
        self.theme = QComboBox()
        for k in ("theme_system", "theme_light", "theme_dark"):
            self.theme.addItem(t(k))
        self.theme.setCurrentIndex({"system": 0, "light": 1, "dark": 2}.get(cfg.get("theme", "system"), 0))
        form.addRow(t("set_theme"), self.theme)
        self.style_combo = QComboBox()
        for k in ("clean", "site", "soft", "vivid", "muted", "fluent", "material", "red"):
            self.style_combo.addItem(t("style_" + k), k)
        self.style_combo.setCurrentIndex(max(0, self.style_combo.findData(cfg.get("ui_style", "soft"))))
        form.addRow(t("set_style"), self.style_combo)
        self.mica = QCheckBox(t("mica_set")); self.mica.setChecked(bool(cfg.get("mica", True)))
        if not winint.mica_supported():
            self.mica.setEnabled(False); self.mica.setToolTip(t("mica_na"))
        else:
            self.style_combo.currentIndexChanged.connect(
                lambda _i: self.mica.setEnabled(self.style_combo.currentData() == "fluent"))
            self.mica.setEnabled(self.style_combo.currentData() == "fluent")
        form.addRow("", self.mica)
        self.pbar = QComboBox()
        self.pbar.addItem(t("pb_classic"), "classic")
        self.pbar.addItem(t("pb_rounded"), "rounded")
        self.pbar.addItem(t("pb_thin"), "thin")
        self.pbar.setCurrentIndex(max(0, self.pbar.findData(cfg.get("progress_style", "classic"))))
        form.addRow(t("pb_style"), self.pbar)
        self.pm_style = QComboBox()
        self.pm_style.addItem(t("pm_grid"), "grid")
        self.pm_style.addItem(t("pm_bar"), "bar")
        self.pm_style.setCurrentIndex(max(0, self.pm_style.findData(cfg.get("piecemap_style", "grid"))))
        form.addRow(t("set_piecemap_style"), self.pm_style)
        self.name_icon = QComboBox()
        self.name_icon.addItem(t("ni_state"), "state")
        self.name_icon.addItem(t("ni_type"), "type")
        self.name_icon.setCurrentIndex(max(0, self.name_icon.findData(cfg.get("name_icon", "state"))))
        form.addRow(t("ni_label"), self.name_icon)
        self.kpi_mode = QComboBox()
        for k in ("line", "big", "off"):
            self.kpi_mode.addItem(t("kpi_" + k), k)
        self.kpi_mode.setCurrentIndex(max(0, self.kpi_mode.findData(cfg.get("kpi_mode", "line"))))
        self.kpi_mode.setToolTip(t("kpi_tip"))
        form.addRow(t("kpi_label"), self.kpi_mode)
        self.compact = QCheckBox(t("compact_set")); self.compact.setChecked(bool(cfg.get("compact_list")))
        form.addRow("", self.compact)
        self.grid = QCheckBox(t("grid_set")); self.grid.setChecked(bool(cfg.get("list_grid")))
        form.addRow("", self.grid)
        self.lang = QComboBox(); self.lang.addItems(["Русский", "English"])
        self.lang.setCurrentIndex(1 if cfg.get("language") == "en" else 0)
        form.addRow(t("set_lang"), self.lang)
        form.addRow(_section(t("sp_window"), None))
        self.tray = QCheckBox(t("set_tray")); self.tray.setChecked(cfg["minimize_to_tray"])
        self.mini_cb = QCheckBox(t("set_mini")); self.mini_cb.setChecked(cfg.get("mini_widget", False))
        self.title_speed = QCheckBox(t("set_title_speed")); self.title_speed.setChecked(cfg.get("speed_in_title", True))
        for w in (self.tray, self.mini_cb, self.title_speed):
            form.addRow(w)
        self.confirm_quit = QCheckBox(t("set_confirm_quit")); self.confirm_quit.setChecked(cfg.get("confirm_quit", True))
        form.addRow(self.confirm_quit)

        # ── Advanced
        form = page("sp_adv", "fa6s.gears", "secondary")
        form.addRow(note(t("sp_adv_hint")))

        # ── Advanced → Scheduler
        form = page("set_grp_sched", "fa6s.clock", "orange", "sp_adv")
        self.sch_on = QCheckBox(t("sch_enable")); self.sch_on.setChecked(cfg.get("sched_enabled", False))
        form.addRow(self.sch_on)
        self.sch_from = QTimeEdit(QTime.fromString(cfg.get("sched_from", "08:00"), "HH:mm"))
        self.sch_to = QTimeEdit(QTime.fromString(cfg.get("sched_to", "23:00"), "HH:mm"))
        for te in (self.sch_from, self.sch_to):
            te.setDisplayFormat("HH:mm")
        trow = QHBoxLayout()
        trow.addWidget(self.sch_from); trow.addWidget(QLabel(t("sch_to"))); trow.addWidget(self.sch_to); trow.addStretch()
        form.addRow(t("sch_from"), trow)
        self.sch_dl = spin(cfg.get("sched_dl", 0), 0, 10_000_000, kib, t("unlimited"))
        self.sch_ul = spin(cfg.get("sched_ul", 0), 0, 10_000_000, kib, t("unlimited"))
        form.addRow(t("sch_dl"), self.sch_dl)
        form.addRow(t("sch_ul"), self.sch_ul)

        # ── Advanced → Power & disk
        form = page("set_grp_power", "fa6s.bolt", "warning", "sp_adv")
        self.awake = QCheckBox(t("set_awake")); self.awake.setChecked(cfg.get("keep_awake", True))
        self.awake_seed = QCheckBox(t("set_awake_seed")); self.awake_seed.setChecked(cfg.get("keep_awake_seed", False))
        form.addRow(self.awake)
        form.addRow(self.awake_seed)
        self.min_free = spin(cfg.get("min_free_gb", 0), 0, 100_000, " GB", t("pm_off"))
        form.addRow(t("set_min_free"), self.min_free)

        # ── Advanced → Disk & cache
        form = page("sp_disk", "fa6s.hard-drive", "teal", "sp_adv")
        prow = QHBoxLayout()
        for key, ic in (("hdd", "fa6s.compact-disc"), ("ssd", "fa6s.bolt"),
                        ("lowram", "fa6s.memory"), ("default", "fa6s.rotate-left")):
            b = QPushButton(icon(ic, "primary"), t("dk_" + key))
            b.clicked.connect(lambda _=False, k=key: self._disk_preset(k))
            prow.addWidget(b)
        prow.addStretch()
        form.addRow(_section(t("dk_presets"), None))
        form.addRow(prow)
        form.addRow(note(t("dk_preset_note")))
        form.addRow(_section(t("dk_files"), None))
        self.prealloc = QCheckBox(t("dk_prealloc")); self.prealloc.setChecked(cfg.get("preallocate", False))
        form.addRow(self.prealloc)
        form.addRow(note(t("dk_prealloc_note")))
        self.file_pool = spin(cfg.get("file_pool", 40), 4, 5000)
        form.addRow(t("dk_file_pool"), self.file_pool)
        form.addRow(_section(t("dk_write"), None))
        self.wmode = QComboBox()
        for k in ("mmap", "auto", "pwrite"):
            self.wmode.addItem(t("dk_mode_" + k), k)
        form.addRow(t("dk_mode"), self.wmode)
        form.addRow(note(t("dk_mode_note")))
        self.oscache = QComboBox()
        for k, lab in (("enable", "dk_cache_enable"), ("disable", "dk_cache_disable"), ("write_through", "dk_cache_wt")):
            self.oscache.addItem(t(lab), k)
        form.addRow(t("dk_cache"), self.oscache)
        self.dqueue = spin(cfg.get("disk_queue_mb", 100), 1, 4096, " MiB")
        form.addRow(t("dk_queue"), self.dqueue)
        form.addRow(note(t("dk_queue_note")))
        self.sendbuf = spin(cfg.get("send_buffer_kb", 500), 16, 65536, " KiB")
        form.addRow(t("dk_sendbuf"), self.sendbuf)
        form.addRow(_section(t("dk_threads"), None))
        self.aio = spin(cfg.get("aio_threads", 10), 1, 64)
        form.addRow(t("dk_aio"), self.aio)
        self.hthreads = spin(cfg.get("hashing_threads", 1), 1, 32)
        form.addRow(t("dk_hash"), self.hthreads)
        form.addRow(note(t("dk_hash_note")))
        self.checkmem = spin(cfg.get("checking_mem_mb", 4), 1, 1024, " MiB")
        form.addRow(t("dk_checkmem"), self.checkmem)
        self._disk_fill(cfg)
        if self._engine is not None:
            form.addRow(_section(t("dk_now"), "fa6s.chart-line", "teal"))
            self.disk_live = note(t("dk_live_none"))
            self.disk_live.setTextFormat(Qt.RichText)
            form.addRow(self.disk_live)
            self._disk_timer = QTimer(self)
            self._disk_timer.timeout.connect(self._disk_refresh)
            self._disk_timer.start(1000)

        if self._mat:
            for fm in self._forms:
                switchify(fm)
        self.nav.expandAll()
        self.nav.currentItemChanged.connect(
            lambda it, _: it is not None and self.stack.setCurrentIndex(it.data(0, Qt.UserRole)))
        self.nav.setCurrentItem(self._items["sp_conn"])

        # bottom action bar, like the staff panel's sticky save bar: what changed + the buttons
        bar = QFrame(); bar.setObjectName("actionBar")
        bar.setStyleSheet(f"QFrame#actionBar {{ background: {C['body_bg']}; border-top: 1px solid {C['border']}; }}")
        btns = QHBoxLayout(bar)
        btns.setContentsMargins(18, 10, 18, 10)
        self.dirty_icon = QLabel()
        self.dirty_icon.setPixmap(qta.icon("fa6s.circle-exclamation", color=C["warning"]).pixmap(16, 16))
        self.dirty_lbl = QLabel()
        self.dirty_lbl.setStyleSheet(f"color: {C['warning_text']}; font-weight: 600;")
        btns.addWidget(self.dirty_icon); btns.addWidget(self.dirty_lbl)
        btns.addStretch()
        self.reset_btn = QPushButton(icon("fa6s.rotate-left"), t("sb_reset"))
        cancel = QPushButton(t("cancel"))
        self.apply_btn = QPushButton(t("apply"))
        ok = QPushButton(t("sb_save")); ok.setObjectName("primary"); ok.setDefault(True)
        for b in (self.reset_btn, cancel, self.apply_btn, ok):
            b.setMinimumWidth(110)
            btns.addWidget(b)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.reset_requested = False
        self.reset_btn.clicked.connect(self._reset)
        self.apply_btn.clicked.connect(self._apply)
        self.apply_btn.setVisible(on_apply is not None)
        outer.setContentsMargins(0, 0, 0, 0)
        body.setContentsMargins(12, 12, 12, 10)
        outer.addWidget(bar)
        self._baseline = self.result_cfg(False)
        self._dirty_timer = QTimer(self)
        self._dirty_timer.timeout.connect(self._check_dirty)
        self._dirty_timer.start(400)
        self._check_dirty()

    def open_page(self, key: str):
        it = self._items.get(key)
        if it is not None:
            self.nav.setCurrentItem(it)

    def _orphan_copies(self):
        """Copies .torrent: list copies whose torrent is gone from the client (folders as typed here)."""
        eng = getattr(self.parent(), "engine", None)
        if eng is None:
            return
        OrphanCopiesDialog(self, eng, [self.export_dir.text().strip(), self.export_done.text().strip()]).exec()

    def _apply(self):
        if self.on_apply is not None:
            self.on_apply(self.result_cfg())
            self._baseline = self.result_cfg(False)
            self._check_dirty()

    def _check_dirty(self):
        try:
            cur = self.result_cfg(False)
        except Exception:
            return
        n = sum(1 for k, v in cur.items() if self._baseline.get(k) != v)
        self.dirty_lbl.setText(t("sb_dirty", n) if n else "")
        self.dirty_icon.setVisible(bool(n))
        self.reset_btn.setEnabled(bool(n))
        self.apply_btn.setEnabled(bool(n))

    def current_page(self) -> str:
        it = self.nav.currentItem()
        for k, v in self._items.items():
            if v is it:
                return k
        return ""

    def _reset(self):
        """Throw away the changes: the window reopens on the same page with the saved values."""
        self.reset_requested = True
        self.reject()

    def _disk_fill(self, v: dict):
        self.prealloc.setChecked(bool(v.get("preallocate", False)))
        self.wmode.setCurrentIndex(max(0, self.wmode.findData(v.get("disk_write_mode", "mmap"))))
        self.oscache.setCurrentIndex(max(0, self.oscache.findData(v.get("disk_os_cache", "enable"))))
        self.dqueue.setValue(int(v.get("disk_queue_mb", 100)))
        self.aio.setValue(int(v.get("aio_threads", 10)))
        self.hthreads.setValue(int(v.get("hashing_threads", 1)))
        self.checkmem.setValue(int(v.get("checking_mem_mb", 4)))
        self.file_pool.setValue(int(v.get("file_pool", 40)))
        self.sendbuf.setValue(int(v.get("send_buffer_kb", 500)))

    def _disk_preset(self, key: str):
        from .engine import DISK_PRESETS
        self._disk_fill(DISK_PRESETS.get(key) or config.DEFAULTS)

    def _disk_refresh(self):
        d = getattr(self._engine, "disk", None)
        if not d:
            return
        txt = t("dk_live", fmt_size(d["write"]), fmt_size(d["read"]), fmt_size(d["hash"]),
                fmt_size(d["queued"]), d["jobs"], d["blocked"], d["files"])
        if d["queued"] >= self.dqueue.value() * (1 << 20) * 0.9 or d["blocked"]:
            txt += f'<br><span style="color:{C["danger"]}">{html.escape(t("dk_live_busy"))}</span>'
        self.disk_live.setText(txt)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, t("choose_folder"), self.path.text())
        if d:
            self.path.setText(d)

    def _pick_ipf(self):
        f, _ = QFileDialog.getOpenFileName(self, t("set_ipfilter"), "",
                                           "IP filter (*.dat *.p2p *.txt *.gz *.zip);;* (*)")
        if f:
            self.ipf.setText(f)

    def _clear_bans(self):
        if self._engine:
            self._engine.clear_bans()
        self.unban.setText(t("set_unban", 0))
        self.unban.setEnabled(False)

    def _assoc(self):
        try:
            winint.register_associations()
            self.assoc_btn.setText(t("assoc_default"))
            QMessageBox.information(self, APP_TITLE, t("assoc_done"))
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, str(e))

    def result_cfg(self, side_effects: bool = True) -> dict:
        """The settings as edited. side_effects=False (the "changed" counter) touches nothing:
        no autostart registry write, and a copy instead of the dialog's own dict."""
        if side_effects and self.autostart is not None:
            try:
                winint.set_autostart(self.autostart.isChecked())
            except OSError:
                pass
        import copy
        c = self.cfg if side_effects else copy.deepcopy(self.cfg)
        c.update(save_path=self.path.text(), port=self.port.value(), dl_limit=self.dl.value(),
                 ul_limit=self.ul.value(), active_downloads=self.act_dl.value(),
                 max_connections=self.max_conn.value(), conn_per_torrent=self.conn_pt.value(),
                 upload_slots=self.up_slots.value(), slots_per_torrent=self.slots_pt.value(),
                 active_seeds=self.act_seed.value(), dht=self.dht.isChecked(),
                 lsd=self.lsd.isChecked(), upnp=self.upnp.isChecked(),
                 random_port=self.random_port.isChecked(), utp=bool(self.utp.currentData()),
                 proxy_type=self.px_type.currentData(), proxy_host=self.px_host.text().strip(),
                 proxy_port=self.px_port.value(), proxy_auth=self.px_auth.isChecked(),
                 proxy_user=self.px_user.text(), proxy_pass=self.px_pass.text(),
                 proxy_peers=self.px_peers.isChecked(), proxy_hostnames=self.px_dns.isChecked(),
                 auto_trackers_on=self.auto_trk_on.isChecked(), auto_trackers=self.auto_trk.toPlainText().strip(),
                 add_subfolder=self.add_sub.isChecked(), delete_torrent_file=self.del_torrent.isChecked(),
                 sequential_download=self.seq_dl.isChecked(), first_last_first=self.first_last.isChecked(),
                 rss_enabled=self.rss_on.isChecked(), rss_interval=self.rss_min.value(),
                 new_on_top=self.new_top.isChecked(), announce_all=self.ann_all.isChecked(),
                 piecemap_style=self.pm_style.currentData(),
                 minimize_to_tray=self.tray.isChecked(), confirm_quit=self.confirm_quit.isChecked(),
                 show_add_dialog=self.show_add.isChecked(), check_updates=self.upd.isChecked(),
                 toasts=self.toasts.isChecked() if self.toasts is not None else c.get("toasts", True),
                 stop_ratio=self.stop_ratio.value(), stop_hours=self.stop_hours.value(),
                 sched_enabled=self.sch_on.isChecked(),
                 sched_from=self.sch_from.time().toString("HH:mm"),
                 sched_to=self.sch_to.time().toString("HH:mm"),
                 sched_dl=self.sch_dl.value(), sched_ul=self.sch_ul.value(),
                 alt_dl=self.alt_dl.value(), alt_ul=self.alt_ul.value(),
                 incomplete_ext=self.inc_ext.isChecked(),
                 categories=self.cats.categories(), add_rules=self.add_rules.rules(),
                 tracker_rules=self.tr_rules.rules(), ban_bad_peers=self.ban_bad.isChecked(),
                 cross_seed=self.cross.isChecked(),
                 keep_awake=self.awake.isChecked(), keep_awake_seed=self.awake_seed.isChecked(),
                 min_free_gb=self.min_free.value(), done_open_folder=self.done_open.isChecked(), done_convert=self.done_conv.isChecked(),
                 done_cmd=self.done_cmd.text().strip(), mini_widget=self.mini_cb.isChecked(),
                 speed_in_title=self.title_speed.isChecked(),
                 watch_dir=self.watch.text().strip(), watch_category=self.watch_cat.currentData() or "",
                 move_done_dir=self.move_done.text().strip(), move_done_by_category=self.move_bycat.isChecked(),
                 export_dir=self.export_dir.text().strip(), export_done_dir=self.export_done.text().strip(),
                 export_drop=self.export_drop.isChecked(),
                 bind_interface=self.iface.currentData() or "", encryption=self.enc.currentData(),
                 ip_filter=self.ipf.text().strip(), geoip=self.geoip.isChecked(),
                 theme=("system", "light", "dark")[self.theme.currentIndex()],
                 ui_style=self.style_combo.currentData(), progress_style=self.pbar.currentData(),
                 kpi_mode=self.kpi_mode.currentData(), delete_to_trash=self.to_trash.isChecked(),
                 name_icon=self.name_icon.currentData(), mica=self.mica.isChecked(),
                 compact_list=self.compact.isChecked(), list_grid=self.grid.isChecked(),
                 preallocate=self.prealloc.isChecked(), disk_write_mode=self.wmode.currentData(),
                 disk_os_cache=self.oscache.currentData(), disk_queue_mb=self.dqueue.value(),
                 aio_threads=self.aio.value(), hashing_threads=self.hthreads.value(),
                 checking_mem_mb=self.checkmem.value(), file_pool=self.file_pool.value(),
                 send_buffer_kb=self.sendbuf.value(),
                 language="en" if self.lang.currentIndex() == 1 else "ru")
        return c


def free_space(path: str) -> int | None:
    p = os.path.abspath(path or ".")
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


class PathCombo(QComboBox):
    """Editable folder field with a drop-down of recent folders, the default folder and category
    folders. Keeps the QLineEdit-like API (text / setText / textChanged) the dialog code uses."""
    def __init__(self, cfg: dict, current: str, used: list[str] = ()):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setMaxVisibleItems(16)
        self.textChanged = self.editTextChanged
        seen: set[str] = set()
        ic_recent = icon("fa6s.clock-rotate-left")
        ic_def = icon("fa6s.house", "primary")
        ic_cat = icon("fa6s.tag", "purple")

        def add(path: str, ic, note: str = ""):
            if not path:
                return
            key = os.path.normcase(os.path.normpath(path))
            if key in seen:
                return
            seen.add(key)
            self.addItem(ic, path, path)
            if note:
                self.setItemData(self.count() - 1, note, Qt.ToolTipRole)

        add(cfg.get("save_path", ""), ic_def, t("path_default"))
        for c in cfg.get("categories", []):
            add(c.get("path", ""), ic_cat, t("path_category", c.get("name", "")))
        for pth in cfg.get("recent_paths", []):
            add(pth, ic_recent, t("path_recent"))
        ic_used = icon("fa6s.folder", "warning")
        for pth in used:                         # folders of torrents already in the client
            add(pth, ic_used, t("path_used"))
        self.setEditText(current)

    def text(self) -> str:
        return self.currentText()

    def setText(self, value: str) -> None:
        self.setEditText(value)


def remember_path(cfg: dict, path: str, keep: int = 12) -> None:
    """Put a used save folder on top of the drop-down history."""
    if not path:
        return
    norm = os.path.normcase(os.path.normpath(path))
    rest = [p for p in cfg.get("recent_paths", []) if os.path.normcase(os.path.normpath(p)) != norm]
    cfg["recent_paths"] = [path] + rest[:keep - 1]


def _torrent_meta(path: str) -> dict:
    """Top-level 'publisher' / 'publisher-url' of a .torrent (rutracker and others write them)."""
    import libtorrent as lt
    try:
        with open(path, "rb") as f:
            d = lt.bdecode(f.read()) or {}
    except Exception:
        return {}
    out = {}
    for k in ("publisher", "publisher-url"):
        v = d.get(k.encode()) or d.get(k)
        if isinstance(v, bytes):
            v = v.decode("utf-8", "replace")
        if v:
            out[k] = str(v)
    return out


class DiskBar(QWidget):
    """BitComet's disk strip: used space, what this torrent will take, free space — with the numbers."""
    def __init__(self):
        super().__init__()
        self.total = self.free = self.need = 0
        self.setFixedHeight(30)

    def set_values(self, total: int, free: int, need: int):
        self.total, self.free, self.need = total, free, need
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        clip = QPainterPath(); clip.addRoundedRect(r, 6, 6)
        p.setClipPath(clip)
        p.fillRect(r, QColor(C["body_bg"]))
        if self.total:
            used = self.total - self.free
            x_used = r.width() * used / self.total
            c = QColor(C["primary"]); c.setAlpha(70)
            p.fillRect(QRectF(r.left(), r.top(), x_used, r.height()), c)
            short = self.need > self.free
            w_need = r.width() * min(self.need, self.free if not short else self.total - used) / self.total
            c2 = QColor(C["danger" if short else "orange"]); c2.setAlpha(110)
            p.fillRect(QRectF(r.left() + x_used, r.top(), w_need, r.height()), c2)
        p.setClipping(False)
        p.setPen(QPen(QColor(C["border"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, 6, 6)
        p.setPen(QColor(C["body"]))
        if self.total:
            txt = t("ad_disk", fmt_size(self.total), fmt_size(self.free))
            if self.need > self.free:
                txt += "   ·   " + t("ad_no_space")
        else:
            txt = "—"
        p.drawText(r, Qt.AlignCenter, txt)
        p.end()


class AddTorrentDialog(QDialog):
    """New BitTorrent task, laid out like BitComet's: save folder + file name, disk strip,
    torrent contents with search and type filters, 'Download now' / 'Download later'."""
    KIND_BOXES = (("video", "ad_k_video"), ("audio", "ad_k_audio"), ("image", "ad_k_image"), ("other", "ad_k_other"))

    def __init__(self, cfg: dict, name: str, ti=None, parent=None, cross: dict | None = None,
                 scrape_src: tuple[list[str], bytes] | None = None, meta: dict | None = None,
                 existing: dict | None = None, rule: dict | None = None, rule_path: str = ""):
        """rule: the rule for new torrents that fits this one — its category and folder are filled in.
        existing: Task properties reuse the 'Basic settings' tab for a torrent already in the
        client — {"save_path", "progress": {index: 0..1}, "prios": [...]}."""
        super().__init__(parent)
        self.existing = existing
        self.rule, self.rule_path = rule, rule_path
        _theme_title_bar(self)
        self.setWindowTitle(t("ad_title"))
        self.setWindowIcon(app_icon())
        self.cross_cb = None
        self.cfg = cfg
        self.ti = ti
        self.meta = meta or {}
        self.start_paused = False
        self.leaves: list[tuple[QTreeWidgetItem, int, int]] = []
        self.files = torrent_files(ti) if ti is not None else []
        self.single = ti is not None and len(self.files) == 1 and "/" not in self.files[0][1].replace("\\", "/")
        if self.single:
            self.orig_name = os.path.basename(self.files[0][1])
        elif self.files:               # the folder as it is now (it may have been renamed)
            self.orig_name = self.files[0][1].replace("\\", "/").split("/")[0]
        else:
            self.orig_name = ti.name() if ti is not None else name
        self.resize(940, 820)
        self.setMinimumSize(760, 600)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        mat_add = theme.current_style == "material" and existing is None     # Flud+ layout: Information / Files
        if not mat_add:
            # ── Basic settings ─────────────────────────────────────
            basic = QWidget()
            bl = QVBoxLayout(basic)
            bl.setContentsMargins(6, 10, 6, 6)
            bl.setSpacing(8)
            bl.addWidget(_section(t("ad_save_to"), "fa6s.folder-open", "warning"))
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(8)
            grid.addWidget(QLabel(t("ad_path")), 0, 0)
            used = sorted({r.save_path for r in getattr(getattr(parent, "model", None), "rows", [])})
            self.path = PathCombo(cfg, existing["save_path"] if existing else cfg.get("save_path", ""), used)
            self.path.textChanged.connect(self._update)
            grid.addWidget(self.path, 0, 1)
            b = QPushButton("…")
            b.setToolTip(t("set_browse"))
            b.setFixedWidth(46)
            b.clicked.connect(self._browse)
            grid.addWidget(b, 0, 2)
            self.cat = QComboBox()
            self.cat.addItem(icon("fa6s.tag"), t("cat_none"), "")
            for c in cfg.get("categories", []):
                self.cat.addItem(icon("fa6s.tag", "purple"), c["name"], c["name"])
            self.cat.currentIndexChanged.connect(self._cat_changed)
            self.cat.setToolTip(t("cat_menu"))
            self.cat.setVisible(existing is None)         # Task properties: category is set from the list
            grid.addWidget(self.cat, 0, 3)
            grid.addWidget(QLabel(t("ad_fname" if self.single or ti is None else "ad_folder")), 1, 0)
            self.name_edit = QLineEdit(self.orig_name)
            self.name_edit.setEnabled(ti is not None)
            self.name_edit.textChanged.connect(self._update)
            grid.addWidget(self.name_edit, 1, 1, 1, 3)
            self.subfolder = QCheckBox(t("ad_subfolder"))
            self.subfolder.setChecked(bool(cfg.get("add_subfolder")) and existing is None)
            self.subfolder.setVisible(self.single)
            self.subfolder.toggled.connect(self._update)
            grid.addWidget(self.subfolder, 2, 1, 1, 3)
            grid.setColumnStretch(1, 1)
            bl.addLayout(grid)
            self._rule_row(bl)
            self.disk = DiskBar()
            bl.addWidget(self.disk)
            if existing is None:
                self.seq_cb = QCheckBox(t("ad_sequential")); self.seq_cb.setChecked(bool(cfg.get("sequential_download")))
                self.fl_cb = QCheckBox(t("ad_first_last")); self.fl_cb.setChecked(bool(cfg.get("first_last_first")))
                order_row = QHBoxLayout()
                order_row.addWidget(self.seq_cb); order_row.addSpacing(18); order_row.addWidget(self.fl_cb); order_row.addStretch()
                bl.addLayout(order_row)

            bl.addWidget(_section(t("ad_contents"), "fa6s.box-open", "primary"))
            info = QGridLayout()
            info.setHorizontalSpacing(14)
            info.setVerticalSpacing(4)
            for r, (k, v) in enumerate((("gen_name", name),
                                        ("gen_size", fmt_size(sum(f[2] for f in self.files)) if self.files else "—"))):
                lab = QLabel(t(k)); lab.setObjectName("rowLbl")
                val = QLabel(v); val.setObjectName("rowVal"); val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                info.addWidget(lab, r, 0)
                info.addWidget(val, r, 1)
            pub = self.meta.get("publisher") or ""
            pub_url = self.meta.get("publisher-url") or ""
            lab = QLabel(t("ad_publisher")); lab.setObjectName("rowLbl")
            info.addWidget(lab, 2, 0)
            pub_lbl = QLabel()
            pub_lbl.setTextFormat(Qt.RichText)
            pub_lbl.setOpenExternalLinks(True)
            if pub_url:
                pub_lbl.setText(f'<a href="{html.escape(pub_url)}" style="color:{C["primary"]}">{html.escape(pub or pub_url)}</a>')
            else:
                pub_lbl.setText(html.escape(pub) or "—")
            info.addWidget(pub_lbl, 2, 1)
            # seeds / leechers asked from the tracker in the background (scrape)
            self.health = QLabel(); self.health.setObjectName("meta"); self.health.setTextFormat(Qt.RichText)
            info.addWidget(self.health, 3, 0, 1, 2)
            if theme.current_style == "material" and ti is not None:        # Material "Information" block
                import datetime
                try:
                    ih = ti.info_hashes()
                    h = str(ih.v1 if ih.has_v1() else ih.v2)
                except Exception:
                    h = ""
                ts = ti.creation_date()
                extra = (("gen_hash1", h), ("gen_comment", ti.comment()),
                         ("gen_created", datetime.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else ""))
                for r, (k, v) in enumerate((e for e in extra if e[1]), start=4):
                    lab = QLabel(t(k)); lab.setObjectName("rowLbl")
                    val = QLabel(v); val.setObjectName("rowVal"); val.setWordWrap(True)
                    val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    info.addWidget(lab, r, 0, Qt.AlignTop)
                    info.addWidget(val, r, 1)
            info.setColumnStretch(1, 1)
            top = QHBoxLayout()
            top.addLayout(info, 1)
            self.search = QLineEdit()
            self.search.setPlaceholderText(t("ad_search"))
            self.search.addAction(icon("fa6s.magnifying-glass"), QLineEdit.LeadingPosition)
            self.search.setFixedWidth(280)
            self.search.textChanged.connect(self._filter)
            self.search.setVisible(ti is not None)
            top.addWidget(self.search, 0, Qt.AlignBottom)
            bl.addLayout(top)

            self.kind_cbs: dict[str, QCheckBox] = {}
            if ti is not None:
                self.tree = QTreeWidget()
                self.tree.setHeaderLabels([t("file_name"), t("col_size")] + (["%"] if existing else []))
                self.tree.setRootIsDecorated(True)
                self.tree.setUniformRowHeights(True)
                hh = self.tree.header()
                hh.setStretchLastSection(False)
                hh.setSectionResizeMode(0, QHeaderView.Stretch)
                hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
                if existing:
                    hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
                self._fill(self.files)
                self.tree.itemChanged.connect(lambda *_: self._update())
                bl.addWidget(self.tree, 1)
                sel = QHBoxLayout()
                self.all_cb = QCheckBox(t("ad_all_n", len(self.leaves)))
                self.all_cb.setTristate(True)
                self.all_cb.clicked.connect(lambda: self._check(lambda k: True, self.all_cb.checkState() != Qt.Unchecked))
                sel.addWidget(self.all_cb)
                sel.addSpacing(16)
                self.sel_lbl = QLabel(); self.sel_lbl.setObjectName("meta")
                sel.addWidget(self.sel_lbl)
                sel.addStretch()
                kinds = {self._kind(lf.text(0)) for lf, _, _ in self.leaves}
                for k, key in self.KIND_BOXES:
                    cb = QCheckBox(t(key))
                    cb.setTristate(True)
                    cb.setEnabled(k in kinds)
                    cb.clicked.connect(lambda _=False, k=k, cb=cb: self._check(
                        lambda kk, k=k: kk == k, cb.checkState() != Qt.Unchecked))
                    sel.addWidget(cb)
                    self.kind_cbs[k] = cb
                bl.addLayout(sel)
            else:
                note = QLabel(t("ad_magnet_note")); note.setObjectName("meta"); note.setWordWrap(True)
                bl.addWidget(note)
                bl.addStretch()
            tabs.addTab(basic, icon("fa6s.sliders"), t("ad_tab_basic"))
            self.tabs, self.basic_tab = tabs, basic
            if theme.current_style == "material":
                tabs.tabBar().setExpanding(True)
        else:
            basic, bl, pub, pub_url = self._build_material_pages(tabs, lay, name, ti, scrape_src)
            self.tabs, self.basic_tab = tabs, basic
            tabs.tabBar().setExpanding(True)

        # ── Advanced · Publisher · Download order (same tabs as Task properties) ──
        if cross:
            self.cross_cb = QCheckBox(t("cross_offer", cross["name"], cross["save_path"]))
            self.cross_cb.setChecked(True)
            self.cross_cb.setStyleSheet(f"color:{C['success_text'] if theme.current_name == 'dark' else C['success']};"
                                        "font-weight:600;")
            bl.insertWidget(0, self.cross_cb)          # important enough for the first tab
        from . import taskprops
        task = {"trackers": [(tr.url, tr.tier) for tr in ti.trackers()] if ti is not None
                else [(u, 0) for u in (scrape_src[0] if scrape_src else [])],
                "private": bool(ti.priv()) if ti is not None else False,
                "creator": ti.creator() if ti is not None else "",
                "created": ti.creation_date() if ti is not None else 0,
                "comment": ti.comment() if ti is not None else "",
                "publisher": pub, "publisher_url": pub_url,
                "web_seeds": [w["url"] for w in ti.web_seeds()] if ti is not None else [],
                "files": [(i, p_, sz, 0.0, 4) for i, p_, sz in self.files]}
        self.adv = taskprops.AdvancedTab(task)
        self.pubtab = taskprops.PublisherTab(task)
        self.ordertab = taskprops.OrderTab(task) if ti is not None else None
        tabs.addTab(self.adv, icon("fa6s.gears"), t("ad_tab_adv"))
        tabs.addTab(self.pubtab, icon("fa6s.bullhorn"), t("ad_publisher"))
        if self.ordertab is not None:
            tabs.addTab(self.ordertab, icon("fa6s.arrow-down-1-9"), t("tp_order"))
            tabs.currentChanged.connect(lambda _: self.ordertab.set_wanted(
                {idx for lf, idx, _ in self.leaves if lf.checkState(0) == Qt.Checked}))

        if self.cross_cb is not None:          # cross-seed uses the other torrent's folder and all files
            def cross_toggled(on):
                for w in (self.path, self.name_edit, self.subfolder):
                    w.setEnabled(not on)
                if ti is not None:
                    self.tree.setEnabled(not on)
            self.cross_cb.toggled.connect(cross_toggled)
            cross_toggled(True)

        if not mat_add:
            btns = QHBoxLayout()
            btns.addStretch()
            self.ok = QPushButton(icon("fa6s.download", "fab_text" if theme.current_style == "material" else "white"), t("ad_now"))
            self.ok.setObjectName("primary")
            self.ok.setDefault(True)
            self.ok.clicked.connect(self.accept)
            self.later = QPushButton(icon("fa6s.clock"), t("ad_later"))
            self.later.clicked.connect(self._later)
            cancel = QPushButton(t("cancel"))
            cancel.clicked.connect(self.reject)
            for w in (self.ok, self.later, cancel):
                w.setMinimumWidth(150)
                btns.addWidget(w)
            lay.addLayout(btns)

        self._scrape_res = None
        if scrape_src and scrape_src[0]:
            self.health.setText("&#8987; " + t("scr_wait"))
            import threading
            from .netx import scrape

            def work():
                try:
                    self._scrape_res = ("ok", scrape(*scrape_src))
                except Exception as e:
                    self._scrape_res = ("ok", {"error": str(e), "host": ""})
            threading.Thread(target=work, daemon=True).start()
            self._scrape_timer = QTimer(self)
            self._scrape_timer.timeout.connect(self._scrape_done)
            self._scrape_timer.start(200)
        else:
            self.health.hide()
        if self.rule:
            self._use_rule()
        self._update()

    def _build_material_pages(self, tabs, lay, name, ti, scrape_src):
        """Flud+ add dialog: Cancel / title / Later / round "+" on top, then two tabs — Information
        (name, path + free space, size, files, two switches, seeding limits, hash) and Files."""
        cfg = self.cfg

        def cap(text):
            lab = QLabel(text.upper()); lab.setObjectName("rowLbl")
            return lab

        # top bar
        head = QWidget(); hl = QHBoxLayout(head); hl.setContentsMargins(4, 0, 4, 0)
        cancel = QPushButton(t("ad_reject")); cancel.setObjectName("materialLink")
        cancel.setCursor(Qt.PointingHandCursor); cancel.clicked.connect(self.reject)
        title = QLabel(t("ad_title")); title.setObjectName("title")
        self.later = QPushButton(t("ad_later")); self.later.setObjectName("materialLink")
        self.later.setCursor(Qt.PointingHandCursor); self.later.clicked.connect(self._later)
        self.ok = QPushButton(icon("fa6s.plus", "fab_text"), "")
        self.ok.setObjectName("materialRound"); self.ok.setFixedSize(46, 46); self.ok.setIconSize(QSize(20, 20))
        self.ok.setToolTip(t("ad_now")); self.ok.setDefault(True); self.ok.setCursor(Qt.PointingHandCursor)
        self.ok.clicked.connect(self.accept)
        hl.addWidget(cancel); hl.addSpacing(8); hl.addWidget(title); hl.addStretch()
        hl.addWidget(self.later); hl.addSpacing(6); hl.addWidget(self.ok)
        lay.insertWidget(0, head)

        # ── Information
        info = QWidget()
        bl = QVBoxLayout(info)
        bl.setContentsMargins(18, 14, 18, 10)
        bl.setSpacing(6)
        bl.addWidget(cap(t("ad_fname" if self.single or ti is None else "ad_folder")))
        self.name_edit = QLineEdit(self.orig_name)
        self.name_edit.setEnabled(ti is not None)
        self.name_edit.textChanged.connect(self._update)
        self.name_edit.addAction(icon("fa6s.pencil", "primary"), QLineEdit.TrailingPosition)
        bl.addWidget(self.name_edit)
        bl.addSpacing(8)
        bl.addWidget(cap(t("ad_path")))
        prow = QHBoxLayout(); prow.setSpacing(8)
        used = sorted({r.save_path for r in getattr(getattr(self.parent(), "model", None), "rows", [])})
        self.path = PathCombo(cfg, cfg.get("save_path", ""), used)
        self.path.textChanged.connect(self._update)
        prow.addWidget(self.path, 1)
        bb = QToolButton(); bb.setObjectName("iconBtn"); bb.setToolTip(t("set_browse")); bb.setCursor(Qt.PointingHandCursor)
        bb.setIconSize(QSize(18, 18)); bb.clicked.connect(self._browse)
        bb.setIcon(icon("fa6s.pencil", "primary"))
        prow.addWidget(bb)
        self.cat = QComboBox()
        self.cat.addItem(icon("fa6s.tag"), t("cat_none"), "")
        for c in cfg.get("categories", []):
            self.cat.addItem(icon("fa6s.tag", "purple"), c["name"], c["name"])
        self.cat.currentIndexChanged.connect(self._cat_changed)
        self.cat.setToolTip(t("cat_menu"))
        prow.addWidget(self.cat)
        bl.addLayout(prow)
        self._rule_row(bl)
        self.free_lbl = QLabel(); self.free_lbl.setObjectName("meta")
        bl.addWidget(self.free_lbl)
        self.disk = DiskBar(); self.disk.hide()          # kept for _update, the label shows the free space
        self.subfolder = QCheckBox(t("ad_subfolder"))
        self.subfolder.setChecked(bool(cfg.get("add_subfolder")))
        self.subfolder.toggled.connect(self._update)
        sub_row = _SwitchRow(self.subfolder)
        sub_row.setVisible(self.single)
        bl.addWidget(sub_row)
        bl.addSpacing(8)

        tiles = QGridLayout(); tiles.setHorizontalSpacing(24); tiles.setVerticalSpacing(4)
        total = sum(f[2] for f in self.files)
        for col, (k, v) in enumerate(((t("gen_size"), fmt_size(total) if self.files else "—"),
                                      (t("ad_nfiles"), f"{len(self.files):,}".replace(",", "\u00a0") if self.files else "—"))):
            tiles.addWidget(cap(k), 0, col)
            val = QLabel(v); val.setObjectName("rowVal"); tiles.addWidget(val, 1, col)
        tiles.setColumnStretch(2, 1)
        bl.addLayout(tiles)
        bl.addSpacing(8)

        self.seq_cb = QCheckBox(t("ad_sequential")); self.seq_cb.setChecked(bool(cfg.get("sequential_download")))
        self.fl_cb = QCheckBox(t("ad_first_last")); self.fl_cb.setChecked(bool(cfg.get("first_last_first")))
        bl.addWidget(_SwitchRow(self.seq_cb, t("ad_sequential_hint")))
        bl.addWidget(_SwitchRow(self.fl_cb, t("ad_first_last_hint")))
        bl.addSpacing(8)

        bl.addWidget(cap(t("ad_seed_limits")))
        lrow = QHBoxLayout()
        lv = QLabel(t("seed_lim_global")); lv.setObjectName("rowVal")
        lrow.addWidget(lv, 1)
        pen = QToolButton(); pen.setObjectName("iconBtn"); pen.setCursor(Qt.PointingHandCursor)
        pen.setIconSize(QSize(16, 16)); pen.setIcon(icon("fa6s.pencil", "primary")); pen.setToolTip(t("ad_tab_adv"))
        pen.clicked.connect(lambda: tabs.setCurrentWidget(self.adv))
        lrow.addWidget(pen)
        bl.addLayout(lrow)

        pub = self.meta.get("publisher") or ""
        pub_url = self.meta.get("publisher-url") or ""
        if pub or pub_url:
            bl.addSpacing(8)
            bl.addWidget(cap(t("ad_publisher")))
            pub_lbl = QLabel(); pub_lbl.setTextFormat(Qt.RichText); pub_lbl.setOpenExternalLinks(True)
            pub_lbl.setText(f'<a href="{html.escape(pub_url)}" style="color:{C["primary"]}">{html.escape(pub or pub_url)}</a>'
                            if pub_url else html.escape(pub))
            bl.addWidget(pub_lbl)
        if ti is not None:
            import datetime
            try:
                ih = ti.info_hashes()
                h = str(ih.v1 if ih.has_v1() else ih.v2)
            except Exception:
                h = ""
            ts = ti.creation_date()
            for k, v in (("gen_hash1", h), ("gen_comment", ti.comment()),
                         ("gen_created", datetime.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else "")):
                if v:
                    bl.addSpacing(8)
                    bl.addWidget(cap(t(k)))
                    val = QLabel(v); val.setObjectName("rowVal"); val.setWordWrap(True)
                    val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    bl.addWidget(val)
        self.health = QLabel(); self.health.setObjectName("meta"); self.health.setTextFormat(Qt.RichText)
        bl.addSpacing(8)
        bl.addWidget(self.health)
        bl.addStretch()
        info_sc = QScrollArea(); info_sc.setWidgetResizable(True); info_sc.setFrameShape(QFrame.NoFrame)
        info_sc.setWidget(info)
        tabs.addTab(info_sc, t("ad_info_tab"))

        # ── Files
        fpage = QWidget()
        fl = QVBoxLayout(fpage)
        fl.setContentsMargins(8, 10, 8, 6)
        fl.setSpacing(8)
        self.kind_cbs = {}
        self.kind_chips = {}
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("ad_search"))
        self.search.addAction(icon("fa6s.magnifying-glass"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        if ti is not None:
            chips = QHBoxLayout(); chips.setSpacing(8)
            chips.addWidget(self.search, 1)
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels([t("file_name"), t("col_size")])
            self.tree.setRootIsDecorated(True)
            self.tree.setUniformRowHeights(True)
            hh = self.tree.header()
            hh.setStretchLastSection(False)
            hh.setSectionResizeMode(0, QHeaderView.Stretch)
            hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self._fill(self.files)
            self.tree.itemChanged.connect(lambda *_: self._update())
            kinds = {self._kind(lf.text(0)) for lf, _, _ in self.leaves}
            for k, key in self.KIND_BOXES:
                cb = QCheckBox(t(key)); cb.setTristate(True)      # hidden state holder used by _update
                self.kind_cbs[k] = cb
                if k not in kinds:
                    continue
                chip = QPushButton(t(key)); chip.setObjectName("materialChip"); chip.setCheckable(True)
                chip.setCursor(Qt.PointingHandCursor)
                chip.clicked.connect(lambda _=False, k=k, ch=chip: self._check(lambda kk, k=k: kk == k, ch.isChecked()))
                chips.addWidget(chip)
                self.kind_chips[k] = chip
            fl.addLayout(chips)
            links = QHBoxLayout(); links.setSpacing(4)
            self.all_cb = QCheckBox(); self.all_cb.setTristate(True)      # hidden state holder used by _update
            for label, on in (("material_select_all", True), ("material_deselect", False)):
                b = QPushButton(t(label)); b.setObjectName("materialLink"); b.setCursor(Qt.PointingHandCursor)
                b.clicked.connect(lambda _=False, on=on: self._check(lambda k: True, on))
                links.addWidget(b)
            self.sel_lbl = QLabel(); self.sel_lbl.setObjectName("meta")
            links.addStretch(); links.addWidget(self.sel_lbl)
            fl.addLayout(links)
            fl.addWidget(self.tree, 1)
        else:
            self.sel_lbl = QLabel(); self.all_cb = QCheckBox()
            note = QLabel(t("ad_magnet_note")); note.setObjectName("meta"); note.setWordWrap(True)
            fl.addWidget(note); fl.addStretch()
        tabs.addTab(fpage, t("ad_files_tab"))
        return info, bl, pub, pub_url

    def sequential(self) -> bool:
        cb = getattr(self, "seq_cb", None)
        return bool(cb is not None and cb.isChecked())

    def first_last(self) -> bool:
        cb = getattr(self, "fl_cb", None)
        return bool(cb is not None and cb.isChecked())

    def _later(self):
        self.start_paused = True
        self.accept()

    @staticmethod
    def _kind(name: str) -> str:
        k = widgets.kind_of(name)
        return k if k in ("video", "audio", "image") else "other"

    def _scrape_done(self):
        if self._scrape_res is None:
            return
        self._scrape_timer.stop()
        res = self._scrape_res[1]
        dark = theme.current_name == "dark"
        if not res:
            self.health.setText(t("scr_none"))
        elif "error" in res:
            self.health.setText(f'<span style="color:{C["danger"]}">{t("scr_error", res["host"], res["error"][:120])}</span>')
        else:
            alive = res["seeds"] > 0
            col = C["success_text" if dark else "success"] if alive else C["danger"]
            self.health.setText(f'<span style="color:{col};font-weight:600">'
                                f'{t("scr_alive" if alive else "scr_dead")}</span> &nbsp; '
                                + t("scr_counts", res["seeds"], res["peers"], res["done"], res["host"]))

    def use_cross(self) -> bool:
        return self.cross_cb is not None and self.cross_cb.isChecked()

    def _use_rule(self) -> None:
        """Fill in what the matching rule says (the window is complete by now); it can still be changed here."""
        i = self.cat.findData(self.rule.get("category") or "")
        if i > 0:
            self.cat.setCurrentIndex(i)
        if self.rule_path:
            self.path.setText(self.rule_path)

    def _rule_row(self, lay) -> None:
        if not self.rule:
            return
        from . import rules
        text = t("ru_note", rules.title(self.rule))
        if self.rule.get("tags"):
            text += " · " + t("ru_note_tags", ", ".join(self.rule["tags"]))
        lab = QLabel("⚙ " + text)
        lab.setObjectName("meta")
        lab.setWordWrap(True)
        lay.addWidget(lab)

    def _cat_changed(self):
        name = self.cat.currentData() or ""
        path = next((c.get("path", "") for c in self.cfg.get("categories", []) if c["name"] == name), "")
        self.path.setText(path or self.cfg.get("save_path", ""))

    def _fill(self, files):
        folders: dict[tuple, QTreeWidgetItem] = {}
        ic_dir = widgets.folder_icon(False)
        self.tree.blockSignals(True)
        for idx, path, size in files:
            parts = path.replace("\\", "/").split("/")
            parent, key = self.tree.invisibleRootItem(), ()
            for part in parts[:-1]:
                key += (part,)
                it = folders.get(key)
                if it is None:
                    it = QTreeWidgetItem(parent, [part, ""])
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                    it.setCheckState(0, Qt.Checked)
                    it.setIcon(0, ic_dir)
                    folders[key] = it
                parent = it
            ex = self.existing
            leaf = QTreeWidgetItem(parent, [parts[-1], fmt_size(size)]
                                   + ([f"{ex['progress'].get(idx, 0) * 100:.1f}%"] if ex else []))
            leaf.setFlags(leaf.flags() | Qt.ItemIsUserCheckable)
            wanted = not ex or idx >= len(ex.get("prios", [])) or ex["prios"][idx] != 0
            leaf.setCheckState(0, Qt.Checked if wanted else Qt.Unchecked)
            if ex:
                leaf.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            leaf.setIcon(0, widgets.file_icon(parts[-1]))
            leaf.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.leaves.append((leaf, idx, size))

        leaf_size = {id(lf): sz for lf, _, sz in self.leaves}

        def folder_size(it: QTreeWidgetItem) -> int:
            if it.childCount() == 0:
                return leaf_size.get(id(it), 0)
            total = sum(folder_size(it.child(i)) for i in range(it.childCount()))
            it.setText(1, fmt_size(total))
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            return total

        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            folder_size(root.child(i))
        if len(files) <= 300:
            self.tree.expandAll()
        else:
            for i in range(root.childCount()):
                root.child(i).setExpanded(True)
        self.tree.blockSignals(False)

    def _check(self, match, on: bool):
        """Tick / untick every file whose kind matches (Select all, Video, Audio, …)."""
        self.tree.blockSignals(True)
        for leaf, _, _ in self.leaves:
            if match(self._kind(leaf.text(0))):
                leaf.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self.tree.blockSignals(False)
        # folders are auto-tristate: nudge them by re-setting one leaf with signals on
        if self.leaves:
            lf = self.leaves[0][0]
            st = lf.checkState(0)
            lf.setCheckState(0, Qt.Unchecked if st == Qt.Checked else Qt.Checked)
            lf.setCheckState(0, st)
        self._update()

    def _filter(self, text: str):
        text = text.strip().lower()

        def walk(it: QTreeWidgetItem) -> bool:
            if it.childCount() == 0:
                show = not text or text in it.text(0).lower()
            else:
                show = any([walk(it.child(i)) for i in range(it.childCount())])
            it.setHidden(not show)
            return show
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            walk(root.child(i))

    def selected_size(self) -> int:
        return sum(sz for lf, _, sz in self.leaves if lf.checkState(0) == Qt.Checked)

    @staticmethod
    def _tri(on: int, total: int):
        return Qt.Unchecked if on == 0 else Qt.Checked if on == total else Qt.PartiallyChecked

    def _update(self):
        need = 0
        if self.ti is not None:
            shown = self.name_edit.text().strip() or self.orig_name     # the tree shows the new name
            top = self.leaves[0][0] if self.single else self.tree.topLevelItem(0)
            if top is not None and top.text(0) != shown and (self.single or self.tree.topLevelItemCount() == 1):
                self.tree.blockSignals(True)
                top.setText(0, shown)
                self.tree.blockSignals(False)
            need = self.selected_size()
            total = sum(sz for _, _, sz in self.leaves)
            on = sum(1 for lf, _, _ in self.leaves if lf.checkState(0) == Qt.Checked)
            self.sel_lbl.setText(t("ad_selected", fmt_size(need), fmt_size(total)))
            self.all_cb.setCheckState(self._tri(on, len(self.leaves)))
            for k, cb in self.kind_cbs.items():
                mine = [lf for lf, _, _ in self.leaves if self._kind(lf.text(0)) == k]
                if mine:
                    cb.setCheckState(self._tri(sum(1 for lf in mine if lf.checkState(0) == Qt.Checked), len(mine)))
        p = os.path.abspath(self.path.text() or ".")
        while p and not os.path.exists(p) and os.path.dirname(p) != p:
            p = os.path.dirname(p)
        try:
            du = shutil.disk_usage(p)
            self.disk.set_values(du.total, du.free, need)
            free_txt = t("material_free", fmt_size(du.free))
        except OSError:
            self.disk.set_values(0, 0, need)
            free_txt = ""
        fl_ = getattr(self, "free_lbl", None)
        if fl_ is not None:
            short = bool(free_txt) and need > du.free
            fl_.setText(free_txt + (("   ·   " + t("ad_no_space")) if short else ""))
            fl_.setStyleSheet(f"color:{C['danger']};" if short else "")
        for k, chip in getattr(self, "kind_chips", {}).items():
            chip.setChecked(self.kind_cbs[k].checkState() == Qt.Checked)
        name_ok = self.ti is None or bool(self.name_edit.text().strip()) and not any(
            ch in self.name_edit.text() for ch in '\\/:*?"<>|')
        self.name_edit.setStyleSheet("" if name_ok else f"border:1px solid {C['danger']};")
        can = name_ok and (self.ti is None or need > 0 or not self.leaves)
        for b in (self.ok, self.later):
            b.setEnabled(can)
            b.setToolTip("" if can else t("ad_nothing" if name_ok else "ad_bad_name"))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, t("choose_folder"), self.path.text())
        if d:
            self.path.setText(d)

    def renames(self) -> dict[int, str]:
        """New file paths when the name was edited or a subfolder was asked for a single file."""
        if self.ti is None or self.use_cross():
            return {}
        new = self.name_edit.text().strip()
        out = {}
        if self.single:
            idx, path, _ = self.files[0]
            target = new
            if self.subfolder.isChecked():
                target = os.path.splitext(new)[0] + "/" + new
            if target != path:
                out[idx] = target
        elif new and new != self.orig_name:
            for idx, path, _ in self.files:
                parts = path.replace("\\", "/").split("/", 1)
                if len(parts) == 2:
                    out[idx] = new + "/" + parts[1]
        return out

    def task(self) -> dict:
        """Advanced / Publisher / Download order settings, applied right after adding."""
        out = self.adv.result()
        out.update(self.pubtab.result())
        if self.ordertab is not None:
            out.update(self.ordertab.result())
        pub = self.meta.get("publisher", "")
        url = self.meta.get("publisher-url", "")
        if pub or url:
            out.update(publisher=pub, publisher_url=url)
        return out

    def priorities(self) -> list[int] | None:
        """None = everything selected (keep libtorrent defaults)."""
        if self.ti is None or all(lf.checkState(0) == Qt.Checked for lf, _, _ in self.leaves):
            return None
        prios = [PRIO_NORMAL] * self.ti.num_files()
        for lf, idx, _ in self.leaves:
            if lf.checkState(0) != Qt.Checked:
                prios[idx] = PRIO_SKIP
        return prios


class PropertiesDialog(QDialog):
    """'Task properties' like BitComet's: Basic settings (folder, name, files) · Advanced ·
    Publisher · Download order."""
    def __init__(self, name: str, props: dict, parent=None, task: dict | None = None, save_path: str = "",
                 basic: dict | None = None):
        super().__init__(parent)
        from . import taskprops
        _theme_title_bar(self)
        self.setWindowTitle(t("tp_title"))
        self.setWindowIcon(app_icon())
        self.resize(940, 820)
        task = task or {}
        self.orig_path = save_path
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # Basic settings: the add dialog's first tab, filled with this torrent
        self.files_ui = None
        if basic and basic.get("ti") is not None:
            self.files_ui = AddTorrentDialog(basic["cfg"], name, basic["ti"], parent, meta=basic.get("meta"),
                                             existing={"save_path": save_path, "progress": basic["progress"],
                                                       "prios": basic["prios"]})
            self.files_ui.hide()
            page = self.files_ui.basic_tab
            self.files_ui.tabs.removeTab(0)
            tabs.addTab(page, icon("fa6s.sliders"), t("ad_tab_basic"))
        elif save_path:
            page = QWidget()
            f = QFormLayout(page)
            head = _section(name); head.setWordWrap(True)
            f.addRow(head)
            sp = QLabel(save_path); sp.setObjectName("rowVal"); sp.setTextInteractionFlags(Qt.TextSelectableByMouse)
            f.addRow(t("ad_path"), sp)
            f.addRow(QLabel(t("ad_magnet_note")))
            tabs.addTab(page, icon("fa6s.sliders"), t("ad_tab_basic"))

        adv_src = dict(task)
        adv_src.update(super_seed=props["super_seed"], own_limits=bool(props["dl_limit"] or props["ul_limit"]),
                       dl_limit=props["dl_limit"], ul_limit=props["ul_limit"])
        self.adv = taskprops.AdvancedTab(adv_src)
        # stop-seeding rule lives under Advanced (BitComet keeps its seeding rules there too)
        stop = QWidget()
        form = QFormLayout(stop)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow(_section(t("pr_stop"), "fa6s.hand", "danger"))
        self.mode = QComboBox()
        for k in ("pr_mode_global", "pr_mode_custom", "pr_mode_never"):
            self.mode.addItem(t(k))
        self.mode.setCurrentIndex(("global", "custom", "never").index(props["stop_mode"]))
        form.addRow(t("pr_mode"), self.mode)
        self.ratio = QDoubleSpinBox(); self.ratio.setRange(0, 1000); self.ratio.setSingleStep(0.1)
        self.ratio.setDecimals(2); self.ratio.setValue(props["stop_ratio"])
        self.hours = QSpinBox(); self.hours.setRange(0, 100_000); self.hours.setValue(props["stop_hours"])
        form.addRow(t("pr_ratio"), self.ratio)
        form.addRow(t("pr_hours"), self.hours)
        hint = QLabel(t("pr_hint")); hint.setObjectName("meta"); hint.setWordWrap(True)
        form.addRow(hint)
        form.addRow(_section(t("sp_conn_limits"), "fa6s.network-wired", "info"))
        self.max_conn = QSpinBox(); self.max_conn.setRange(0, 65535); self.max_conn.setValue(props.get("max_conn", 0))
        self.max_up = QSpinBox(); self.max_up.setRange(0, 1000); self.max_up.setValue(props.get("max_up", 0))
        for w in (self.max_conn, self.max_up):
            w.setSpecialValueText(t("pr_conn_default"))
        form.addRow(t("set_conn_pt"), self.max_conn)
        form.addRow(t("set_slots_pt"), self.max_up)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self._mode_changed()
        self.adv.layout().addWidget(stop)
        self.pub = taskprops.PublisherTab(task)
        self.order = taskprops.OrderTab(task)
        tabs.addTab(self.adv, icon("fa6s.gears"), t("ad_tab_adv"))
        tabs.addTab(self.pub, icon("fa6s.bullhorn"), t("ad_publisher"))
        tabs.addTab(self.order, icon("fa6s.arrow-down-1-9"), t("tp_order"))

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        bb.button(QDialogButtonBox.Cancel).setText(t("cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def result_files(self) -> dict:
        """Changes on the Basic tab: new folder, renamed files, files (not) to download."""
        if self.files_ui is None:
            return {}
        ui = self.files_ui
        path = ui.path.text().strip()
        return {"save_path": path if path and path != self.orig_path else "",
                "renames": ui.renames(),
                "wanted": {idx for lf, idx, _ in ui.leaves if lf.checkState(0) == Qt.Checked}}

    def _mode_changed(self):
        custom = self.mode.currentIndex() == 1
        self.ratio.setEnabled(custom)
        self.hours.setEnabled(custom)

    def result_props(self) -> dict:
        a = self.adv.result()
        own = a["own_limits"]
        return {"dl_limit": a["dl_limit"] if own else 0, "ul_limit": a["ul_limit"] if own else 0,
                "super_seed": a["super_seed"],
                "stop_mode": ("global", "custom", "never")[self.mode.currentIndex()],
                "stop_ratio": self.ratio.value(), "stop_hours": self.hours.value(),
                "max_conn": self.max_conn.value(), "max_up": self.max_up.value()}

    def result_task(self) -> dict:
        """Tracker list, peer sources, web seeds, download order (limits / super-seed go via result_props)."""
        a = self.adv.result()
        out = {k: v for k, v in a.items() if k not in ("own_limits", "dl_limit", "ul_limit", "super_seed")}
        out.update(self.pub.result())
        out.update(self.order.result())
        return out


class HashThread(QThread):
    done = Signal(str, str)          # out_path, error
    progress = Signal(int, int)      # pieces hashed, total

    def __init__(self, **kw):
        super().__init__()
        self.kw = kw

    def run(self):
        try:
            self.done.emit(create_torrent(progress=lambda d, n: self.progress.emit(d, n), **self.kw), "")
        except Exception as e:
            self.done.emit("", str(e))


class AnalyzeThread(QThread):
    done = Signal(str, object)       # source, result dict (or None)

    def __init__(self, src: str, exclude: bool, fmt: str):
        super().__init__()
        self.src, self.exclude, self.fmt = src, exclude, fmt

    def run(self):
        from .engine import analyze_source
        try:
            self.done.emit(self.src, analyze_source(self.src, self.exclude, self.fmt))
        except Exception:
            self.done.emit(self.src, None)


class CreateTorrentDialog(QDialog):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QPlainTextEdit, QProgressBar
        from .engine import PIECE_SIZES
        _theme_title_bar(self)
        self.setWindowTitle(t("ct_title"))
        self.setMinimumWidth(640)
        self.cfg = cfg
        self.out_path = ""
        self.src_path = ""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(12)
        outer.addWidget(_blue_banner(t("ct_title"), t("ct_banner"), "fa6s.file-circle-plus"))

        card, form = _blue_card(t("ct_card_src"), "fa6s.folder-open")
        outer.addWidget(card)
        self.src = QLineEdit()
        bf = QPushButton(t("ct_file"));   bf.clicked.connect(self._pick_file)
        bd = QPushButton(t("ct_folder")); bd.clicked.connect(self._pick_dir)
        row = QHBoxLayout(); row.addWidget(self.src); row.addWidget(bf); row.addWidget(bd)
        form.addRow(t("ct_source"), row)

        # pre-flight check: files, size, pieces, junk (refreshed as the source / options change)
        self.check_box = QFrame(); self.check_box.setObjectName("card")
        cl = QVBoxLayout(self.check_box); cl.setContentsMargins(12, 8, 12, 8); cl.setSpacing(4)
        self.check_lbl = QLabel(t("ct_chk_pick")); self.check_lbl.setTextFormat(Qt.RichText)
        self.check_lbl.setWordWrap(True)
        cl.addWidget(self.check_lbl)
        self.junk_cb = QCheckBox(); self.junk_cb.setChecked(cfg.get("ct_exclude_junk", True)); self.junk_cb.hide()
        self.junk_cb.toggled.connect(lambda _: self._schedule_check())
        cl.addWidget(self.junk_cb)
        form.addRow(self.check_box)
        self._an: dict | None = None
        self._an_threads: list = []
        self._check_timer = QTimer(self); self._check_timer.setSingleShot(True); self._check_timer.setInterval(400)
        self._check_timer.timeout.connect(self._run_check)
        self.src.textChanged.connect(lambda _: self._schedule_check())

        def text_box(value, ph, h=58):
            e = QPlainTextEdit(value)
            e.setPlaceholderText(ph)
            e.setFixedHeight(h)
            e.setLineWrapMode(QPlainTextEdit.NoWrap)
            return e

        card, form = _blue_card(t("ct_card_trk"), "fa6s.server")
        outer.addWidget(card)
        self.announce = text_box(cfg.get("announce_url", ""), "https://tracker.example/announce.php?passkey=…")
        form.addRow(t("ct_announce_n"), self.announce)
        self.webseeds = text_box("", "https://mirror.example/files/", 46)
        form.addRow(t("ct_webseeds"), self.webseeds)

        card, form = _blue_card(t("ct_card_opt"), "fa6s.sliders")
        outer.addWidget(card)

        opts = QHBoxLayout()
        self.piece = QComboBox()
        for size in PIECE_SIZES:
            self.piece.addItem(t("ct_piece_auto") if size == 0 else fmt_size(size).replace(".00", ""), size)
        self.piece.setCurrentIndex(max(0, self.piece.findData(cfg.get("ct_piece", 0))))
        self.fmt = QComboBox()
        for k in ("v1", "hybrid", "v2"):
            self.fmt.addItem(t("ct_fmt_" + k), k)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(cfg.get("ct_format", "v1"))))
        opts.addWidget(self.piece)
        opts.addWidget(QLabel(t("ct_format")))
        opts.addWidget(self.fmt, 1)
        form.addRow(t("ct_piece"), opts)
        self.piece.currentIndexChanged.connect(lambda _: self._show_check())
        self.fmt.currentIndexChanged.connect(lambda _: self._schedule_check())

        self.source = QLineEdit(cfg.get("ct_source", ""))
        self.source.setToolTip(t("ct_source_hint"))
        form.addRow(t("ct_src_tag"), self.source)
        self.comment = QLineEdit()
        form.addRow(t("ct_comment"), self.comment)
        self.private = QCheckBox(t("ct_private")); self.private.setChecked(True)
        self.seed = QCheckBox(t("ct_seed")); self.seed.setChecked(True)
        flags = QHBoxLayout(); flags.addWidget(self.private); flags.addSpacing(18); flags.addWidget(self.seed); flags.addStretch()
        form.addRow(flags)
        self.bar = QProgressBar(); self.bar.setTextVisible(True); self.bar.hide()
        outer.addWidget(self.bar)

        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        self.bb.accepted.connect(self._go)
        self.bb.rejected.connect(self.reject)
        outer.addWidget(self.bb)

    def _schedule_check(self):
        self._check_timer.start()

    def _run_check(self):
        src = self.src.text().strip()
        if not src or not os.path.exists(src):
            self._an = None
            self.check_lbl.setText(t("ct_chk_pick"))
            self.junk_cb.hide()
            return
        self.check_lbl.setText(t("ct_chk_wait"))
        th = AnalyzeThread(src, self.junk_cb.isChecked(), self.fmt.currentData())
        th.done.connect(self._check_done)
        th.finished.connect(lambda th=th: self._an_threads.remove(th) if th in self._an_threads else None)
        self._an_threads.append(th)
        th.start()

    def _check_done(self, src: str, res):
        if src != self.src.text().strip():
            return                       # an older source — a newer check is coming
        self._an = res
        self._show_check()

    def _show_check(self):
        a = self._an
        if not a:
            return
        import math
        warn = lambda s: f'<span style="color:{C["warning_text"] if theme.current_name == "dark" else C["orange"]}">⚠ {s}</span>'
        ok = lambda s: f'<span style="color:{C["success_text"] if theme.current_name == "dark" else C["success"]}">✓ {s}</span>'
        piece = self.piece.currentData() or a["auto_piece"] or a["recommended"]
        n = max(1, math.ceil(a["total"] / piece)) if a["total"] else 0
        per_piece = {"v1": 20, "hybrid": 52, "v2": 32}[self.fmt.currentData()]
        lines = [t("ct_chk_files", a["files"], fmt_size(a["total"])),
                 t("ct_chk_pieces", f"{n:,}".replace(",", " "), fmt_size(piece).replace(".00", ""),
                   fmt_size(n * per_piece + 400 * max(1, a["files"])))]
        rec = a["recommended"]
        rec_s = fmt_size(rec).replace(".00", "")
        if piece == rec:
            lines.append(ok(t("ct_chk_rec_ok", rec_s)))
        elif n > 4000:
            lines.append(warn(t("ct_chk_small", rec_s)))
        elif n < 400 and piece > (32 << 10):
            lines.append(warn(t("ct_chk_big", rec_s)))
        else:
            lines.append(t("ct_chk_rec", rec_s))
        junk = a["junk"]
        if junk:
            names = ", ".join(sorted({os.path.basename(p) for p, _ in junk})[:6])
            lines.append(warn(t("ct_chk_junk", len(junk), html.escape(names))))
            self.junk_cb.setText(t("ct_chk_exclude", len(junk), fmt_size(sum(s for _, s in junk))))
            self.junk_cb.show()
        else:
            self.junk_cb.hide()
            lines.append(ok(t("ct_chk_nojunk")))
        if a["zero"]:
            lines.append(warn(t("ct_chk_zero", len(a["zero"]), html.escape(", ".join(os.path.basename(p) for p in a["zero"][:4])))))
        if a["empty"]:
            lines.append(t("ct_chk_empty", len(a["empty"])))
        self.check_lbl.setText("<br>".join(lines))

    def _pick_file(self):
        f, _ = QFileDialog.getOpenFileName(self, t("ct_source"))
        if f:
            self.src.setText(f)

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, t("ct_source"))
        if d:
            self.src.setText(d)

    def _go(self):
        src = self.src.text().strip()
        if not src or not os.path.exists(src):
            return
        name = os.path.basename(os.path.normpath(src))
        out, _ = QFileDialog.getSaveFileName(self, t("ct_title"), name + ".torrent", t("torrent_filter"))
        if not out:
            return
        announce = self.announce.toPlainText().strip()
        self.cfg.update(announce_url=announce, ct_piece=self.piece.currentData(),
                        ct_format=self.fmt.currentData(), ct_source=self.source.text().strip(),
                        ct_exclude_junk=self.junk_cb.isChecked())
        self.bb.setEnabled(False)
        self.setWindowTitle(t("ct_working"))
        self.bar.setRange(0, 0)
        self.bar.show()
        self.src_path = src
        self.th = HashThread(src=src, announce=announce, out_path=out, private=self.private.isChecked(),
                             comment=self.comment.text().strip(), piece_size=self.piece.currentData(),
                             fmt=self.fmt.currentData(), web_seeds=self.webseeds.toPlainText().splitlines(),
                             source=self.source.text().strip(),
                             exclude_junk=self.junk_cb.isChecked() and self.junk_cb.isVisible())
        self.th.progress.connect(self._progress)
        self.th.done.connect(self._finished)
        self.th.start()

    def _progress(self, done, total):
        self.bar.setRange(0, total)
        self.bar.setValue(done)

    def _finished(self, out, err):
        self.bb.setEnabled(True)
        self.bar.hide()
        self.setWindowTitle(t("ct_title"))
        if err:
            QMessageBox.warning(self, t("ct_title"), err)
            return
        self.out_path = out
        QMessageBox.information(self, t("ct_title"), t("ct_done", out))
        self.accept()


class TorrentEditorDialog(QDialog):
    """Editor of a .torrent file (tedit.py): trackers, web seeds, comment, created by, date — the same torrent;
    name, source, private — a new torrent (the window shows the new hash). Not modal: several can be open."""

    def __init__(self, win, path: str = "", data: bytes | None = None, suggested: str = ""):
        super().__init__(win)
        from PySide6.QtWidgets import QDateTimeEdit, QPlainTextEdit, QScrollArea
        from PySide6.QtCore import QDateTime
        self.QDateTime = QDateTime
        _theme_title_bar(self)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAcceptDrops(True)
        self.win = win
        self.tf = None
        self.suggested = suggested
        self._loading = False
        self.setWindowTitle(t("te_title"))
        self.setMinimumWidth(680)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(10)
        outer.addWidget(_blue_banner(t("te_title"), t("te_banner"), "fa6s.file-pen"))
        top = QHBoxLayout()
        self.file_lbl = QLabel(t("te_none"))
        self.file_lbl.setWordWrap(True)
        self.file_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        top.addWidget(self.file_lbl, 1)
        ob = QPushButton(t("te_open"))
        ob.setIcon(icon("fa6s.folder-open", "primary"))
        ob.clicked.connect(self._pick)
        top.addWidget(ob)
        fb = QPushButton(t("ft_btn"))
        fb.setIcon(icon("fa6s.folder-tree", "primary"))
        fb.setToolTip(t("ft_banner"))
        fb.clicked.connect(lambda: self.win.folder_trackers(os.path.dirname(self.tf.path) if self.tf and self.tf.path else ""))
        top.addWidget(fb)
        outer.addLayout(top)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        card, form = _blue_card(t("te_card_same"), "fa6s.server")
        bl.addWidget(card)
        self.trackers = QPlainTextEdit()
        self.trackers.setPlaceholderText("https://tracker.example/announce.php?passkey=…")
        self.trackers.setMinimumHeight(110)
        form.addRow(t("te_trackers"), self.trackers)
        self.seeds = QPlainTextEdit()
        self.seeds.setMinimumHeight(54)
        self.seeds.setMaximumHeight(80)
        form.addRow(t("te_webseeds"), self.seeds)
        self.comment = QPlainTextEdit()
        self.comment.setMinimumHeight(54)
        self.comment.setMaximumHeight(90)
        form.addRow(t("te_comment"), self.comment)
        self.creator = QLineEdit()
        form.addRow(t("te_creator"), self.creator)
        row = QHBoxLayout()
        self.date_on = QCheckBox(t("te_date_on"))
        self.date = QDateTimeEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        nowb = QPushButton(t("te_date_now"))
        nowb.clicked.connect(lambda: (self.date_on.setChecked(True),
                                      self.date.setDateTime(QDateTime.currentDateTime())))
        row.addWidget(self.date_on)
        row.addWidget(self.date, 1)
        row.addWidget(nowb)
        form.addRow(t("te_date"), row)
        form.addRow(_hint_label(t("te_same_hint")))

        card, form = _blue_card(t("te_card_new"), "fa6s.fingerprint")
        bl.addWidget(card)
        self.name = QLineEdit()
        form.addRow(t("te_name"), self.name)
        self.source = QLineEdit()
        self.source.setPlaceholderText(t("te_source_ph"))
        form.addRow(t("te_source"), self.source)
        self.private = QCheckBox(t("te_private"))
        form.addRow(self.private)
        form.addRow(_hint_label(t("te_new_hint")))

        self.facts = QLabel()
        self.facts.setTextFormat(Qt.RichText)
        self.facts.setWordWrap(True)
        self.facts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.facts.setObjectName("card")
        self.facts.setStyleSheet("padding: 8px 12px;")
        bl.addWidget(self.facts)
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet(f"color: {C['danger']}; font-weight: 600; padding: 2px 2px;")
        self.warn.hide()
        bl.addWidget(self.warn)

        btns = QHBoxLayout()
        self.add_btn = QPushButton(t("te_save_add"))
        self.add_btn.setIcon(icon("fa6s.plus", "success"))
        self.add_btn.clicked.connect(self._save_add)
        btns.addWidget(self.add_btn)
        btns.addStretch()
        self.save_as_btn = QPushButton(t("te_save_as"))
        self.save_as_btn.clicked.connect(lambda: self._save(as_new=True))
        btns.addWidget(self.save_as_btn)
        self.save_btn = QPushButton(t("te_save"))
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(lambda: self._save())
        btns.addWidget(self.save_btn)
        close = QPushButton(t("close"))
        close.clicked.connect(self.close)
        btns.addWidget(close)
        outer.addLayout(btns)

        for w in (self.trackers, self.seeds, self.comment):
            w.textChanged.connect(self._sync)
        for w in (self.creator, self.name, self.source):
            w.textChanged.connect(self._sync)
        self.private.toggled.connect(self._sync)
        self.date_on.toggled.connect(self._sync)
        self.date.dateTimeChanged.connect(self._sync)
        self.resize(760, 860)
        if data is not None:
            self.load(data, "")
        elif path:
            self.load_file(path)
        else:
            self._enable(False)

    # loading
    def _enable(self, on: bool):
        for w in (self.trackers, self.seeds, self.comment, self.creator, self.date_on, self.date, self.name,
                  self.source, self.private, self.save_btn, self.save_as_btn, self.add_btn):
            w.setEnabled(on)
        if not on:
            self.facts.setText(t("te_drop"))

    def _pick(self):
        if not self._ask_save():
            return
        last = self.win.cfg.get("last_open_dir") or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, t("te_open"), last, t("torrent_filter"))
        if path:
            self.load_file(path)

    def load_file(self, path: str):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            QMessageBox.warning(self, t("te_title"), t("te_bad", e))
            return
        self.load(data, path)

    def load(self, data: bytes, path: str):
        from . import tedit
        try:
            tf = tedit.TorrentFile(data, path)
        except Exception as e:
            QMessageBox.warning(self, t("te_title"), t("te_bad", e))
            return
        self.tf = tf
        self._loading = True
        self.trackers.setPlainText(tedit.format_trackers(tf.trackers))
        self.seeds.setPlainText("\n".join(tf.webseeds))
        self.comment.setPlainText(tf.comment)
        self.creator.setText(tf.created_by)
        self.date_on.setChecked(tf.creation_date is not None)
        self.date.setDateTime(self.QDateTime.fromSecsSinceEpoch(int(tf.creation_date or tedit.now())))
        self.name.setText(tf.name)
        self.source.setText(tf.source)
        self.private.setChecked(tf.private)
        self._loading = False
        self._snap = self._snapshot()             # what was loaded: «changed» = different from this
        self._enable(True)
        self.save_btn.setEnabled(bool(path))
        self.file_lbl.setText(f"<b>{html.escape(os.path.basename(path))}</b><br>"
                              f"<span style='color:{C['secondary']}'>{html.escape(os.path.dirname(path))}</span>"
                              if path else f"<b>{html.escape(self.suggested or tf.name)}</b> — {t('te_from_client')}")
        self._sync()

    def _snapshot(self) -> tuple:
        return (self.trackers.toPlainText().strip(), self.seeds.toPlainText().strip(),
                self.comment.toPlainText().strip(), self.creator.text().strip(), self.date_on.isChecked(),
                int(self.date.dateTime().toSecsSinceEpoch()) if self.date_on.isChecked() else 0,
                self.name.text().strip(), self.source.text().strip(), self.private.isChecked())

    @property
    def _dirty(self) -> bool:
        return self.tf is not None and getattr(self, "_snap", None) is not None and self._snapshot() != self._snap

    # live state
    def _sync(self, *_):
        from . import tedit
        if self._loading or self.tf is None:
            return
        tf = self.tf
        tf.trackers = tedit.parse_trackers(self.trackers.toPlainText())
        tf.webseeds = [u.strip() for u in self.seeds.toPlainText().splitlines() if u.strip()]
        tf.comment = self.comment.toPlainText().strip()
        tf.created_by = self.creator.text().strip()
        tf.creation_date = int(self.date.dateTime().toSecsSinceEpoch()) if self.date_on.isChecked() else None
        tf.name = self.name.text().strip() or tf._orig_info[0]
        tf.source = self.source.text().strip()
        tf.private = self.private.isChecked()
        self.date.setEnabled(self.date_on.isChecked())
        self.setWindowTitle(t("te_title") + (" *" if self._dirty else ""))
        old1, old2 = tf.old_hashes()
        new1, new2 = tf.new_hashes() if tf.info_changed() else (old1, old2)
        size, nfiles = tf.size_and_files()
        kind = "v1 + v2" if tf.v1 and tf.v2 else ("v2" if tf.v2 else "v1")

        def hrow(label, old, new):
            if not old:
                return ""
            if old == new:
                return f"<tr><td>{label}</td><td><code>{old}</code></td></tr>"
            return (f"<tr><td>{label}</td><td><s><code>{old}</code></s><br>"
                    f"<code style='color:{C['danger']}'>{new}</code></td></tr>")
        piece = tf.piece_length()
        self.facts.setText(
            "<table cellspacing='0' cellpadding='2'>"
            + hrow(t("te_hash") + " v1", old1, new1) + hrow(t("te_hash") + " v2", old2, new2)
            + f"<tr><td>{t('te_format')}</td><td>{kind}{' · ' + t('te_private_on') if tf.private else ''}</td></tr>"
            + f"<tr><td>{t('te_size')}</td><td>{fmt_size(size)} · {t('te_files', nfiles)}"
            + (f" · {t('te_piece', fmt_size(piece))}" if piece else "") + "</td></tr></table>")
        bad = tedit.bad_urls([u for tier in tf.trackers for u in tier]) + \
            tedit.bad_urls(tf.webseeds, ("http://", "https://"))
        msgs = []
        if tf.info_changed():
            msgs.append(t("te_new_warn"))
        if bad:
            msgs.append(t("te_bad_urls", ", ".join(bad[:3])))
        self.warn.setText("\n".join(msgs))
        self.warn.setVisible(bool(msgs))

    # saving
    def _check(self) -> bool:
        from . import tedit
        tf = self.tf
        bad = tedit.bad_urls([u for tier in tf.trackers for u in tier])
        if bad and QMessageBox.question(self, t("te_title"), t("te_bad_urls_q", "\n".join(bad[:8]))) \
                != QMessageBox.Yes:
            return False
        if tf.info_changed() and QMessageBox.question(self, t("te_title"), t("te_new_q")) != QMessageBox.Yes:
            return False
        return True

    def _save(self, as_new: bool = False) -> str:
        if self.tf is None:
            return ""
        self._sync()
        if not self._check():
            return ""
        path = self.tf.path
        if as_new or not path:
            from .engine import _safe_name
            base = os.path.dirname(path) if path else (self.win.cfg.get("last_export_dir") or os.path.expanduser("~"))
            name = _safe_name(self.tf.name or "torrent") + ".torrent"
            path, _ = QFileDialog.getSaveFileName(self, t("te_save_as"), os.path.join(base, name), t("torrent_filter"))
            if not path:
                return ""
            if not path.lower().endswith(".torrent"):
                path += ".torrent"
        try:
            self.tf.save(path)
        except Exception as e:
            QMessageBox.warning(self, t("te_title"), t("te_save_failed", e))
            return ""
        self.load_file(path)                       # what is on disk now, hashes included
        self.win.log_event("torrent", t("te_saved", path))
        self.win.statusBar().showMessage(t("te_saved", path), 6000)
        return path

    def _save_add(self):
        path = self._save(as_new=not (self.tf and self.tf.path)) if (self._dirty or not (self.tf and self.tf.path)) \
            else self.tf.path
        if path:
            self.win.add_items([path])

    def _ask_save(self) -> bool:
        """Unsaved changes: Save / Don't save / Cancel (the site-style box; Esc or ✕ = Cancel)."""
        if not self._dirty:
            return True
        from .swal import Swal
        box = Swal(self, "question", t("te_unsaved"), "",
                   [(t("te_save"), "primary"), (t("te_dont_save"), "danger"), (t("cancel"), "")],
                   default=0, cancel=2)
        r = box.exec()
        if r == 0:
            return bool(self._save())
        return r == 1

    def closeEvent(self, e):
        if not self._ask_save():
            e.ignore()
            return
        super().closeEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith(".torrent") for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(".torrent"):
                if self._ask_save():
                    self.load_file(p)
                return


class OrphanCopiesDialog(QDialog):
    """Settings → Folders → Copies .torrent: copies whose torrent is no longer in the client (removed before
    1.0.62 deleted copies on remove). Ticked ones are deleted or moved to a _removed subfolder."""

    def __init__(self, parent, engine, folders: list[str]):
        super().__init__(parent)
        from PySide6.QtWidgets import QTableWidget, QTableWidgetItem
        _theme_title_bar(self)
        self.setWindowTitle(t("oc_title"))
        self.setMinimumSize(820, 520)
        self.paths = engine.orphan_copies(folders)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(_blue_banner(t("oc_title"), t("oc_banner"), "fa6s.broom"))
        self.tbl = QTableWidget(len(self.paths), 3)
        self.tbl.setHorizontalHeaderLabels(["", t("ft_file"), t("oc_folder")])
        self.tbl.verticalHeader().hide()
        self.tbl.setShowGrid(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.setColumnWidth(0, 30)
        self.tbl.setColumnWidth(2, 260)
        for r, p in enumerate(self.paths):
            ck = QTableWidgetItem()
            ck.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            ck.setCheckState(Qt.Checked)
            self.tbl.setItem(r, 0, ck)
            f = QTableWidgetItem(os.path.basename(p))
            f.setIcon(icon("fa6s.file", "secondary"))
            f.setToolTip(p)
            self.tbl.setItem(r, 1, f)
            self.tbl.setItem(r, 2, QTableWidgetItem(os.path.dirname(p)))
        self.tbl.itemChanged.connect(lambda *_: self._count())
        self.tbl.cellClicked.connect(self._cell_clicked)
        self.tbl.viewport().installEventFilter(self)
        self._pressed = None
        lay.addWidget(self.tbl, 1)
        opts = QHBoxLayout()
        self.all_btn = QPushButton(icon("fa6s.square-check", "primary"), t("ft_all"))
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn = QPushButton(icon("fa6s.square-minus", "secondary"), t("ft_none"))
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        opts.addWidget(self.all_btn)
        opts.addWidget(self.none_btn)
        opts.addStretch()
        lay.addLayout(opts)
        bot = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.RichText)
        bot.addWidget(self.summary, 1)
        cancel = QPushButton(t("cancel"))
        cancel.clicked.connect(self.reject)
        self.move_btn = QPushButton(icon("fa6s.folder-minus", "primary"), "")
        self.move_btn.clicked.connect(lambda: self._apply(move=True))
        self.del_btn = QPushButton(icon("fa6s.trash-can", "danger"), "")
        self.del_btn.clicked.connect(lambda: self._apply(move=False))
        bot.addWidget(cancel)
        bot.addWidget(self.move_btn)
        bot.addWidget(self.del_btn)
        lay.addLayout(bot)
        self._count()

    def eventFilter(self, obj, ev):
        if obj is self.tbl.viewport() and ev.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            r = self.tbl.indexAt(ev.position().toPoint()).row()
            self._pressed = (r, self.tbl.item(r, 0).checkState()) if r >= 0 else None
        return super().eventFilter(obj, ev)

    def _cell_clicked(self, r: int, c: int):
        ck = self.tbl.item(r, 0)
        if ck is None or (c == 0 and not (self._pressed and self._pressed == (r, ck.checkState()))):
            return
        ck.setCheckState(Qt.Unchecked if ck.checkState() == Qt.Checked else Qt.Checked)

    def _check_all(self, on: bool):
        self.tbl.blockSignals(True)
        for r in range(self.tbl.rowCount()):
            self.tbl.item(r, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.tbl.blockSignals(False)
        self._count()

    def _chosen(self) -> list[str]:
        return [p for r, p in enumerate(self.paths) if self.tbl.item(r, 0).checkState() == Qt.Checked]

    def _count(self):
        n = len(self._chosen())
        self.summary.setText(t("oc_summary", len(self.paths), n) if self.paths else t("oc_none"))
        self.move_btn.setText(t("oc_move", n))
        self.del_btn.setText(t("oc_delete", n))
        for b in (self.move_btn, self.del_btn):
            b.setEnabled(n > 0)
        self.all_btn.setEnabled(n < len(self.paths))
        self.none_btn.setEnabled(n > 0)

    def _apply(self, move: bool):
        import shutil
        ch = self._chosen()
        if not move and QMessageBox.question(self, t("oc_title"), t("oc_confirm", len(ch))) != QMessageBox.Yes:
            return
        done, errors = 0, []
        for p in ch:
            try:
                if move:
                    dst_dir = os.path.join(os.path.dirname(p), "_removed")
                    os.makedirs(dst_dir, exist_ok=True)
                    base, ext = os.path.splitext(os.path.basename(p))
                    dst, n = os.path.join(dst_dir, base + ext), 2
                    while os.path.exists(dst):
                        dst, n = os.path.join(dst_dir, f"{base} ({n}){ext}"), n + 1
                    shutil.move(p, dst)
                    if os.path.exists(p + ".bak"):
                        shutil.move(p + ".bak", dst + ".bak")
                else:
                    os.remove(p)
                    if os.path.exists(p + ".bak"):
                        os.remove(p + ".bak")
                done += 1
            except OSError as e:
                errors.append(f"{os.path.basename(p)}: {e}")
        msg = t("oc_moved" if move else "oc_deleted", done)
        if errors:
            msg += "\n\n" + "\n".join(errors[:8])
        QMessageBox.information(self, t("oc_title"), msg)
        self.accept()


class FolderTrackersDialog(QDialog):
    """Replace a tracker address in every .torrent of a folder (a new passkey or domain): a preview of what
    changes in which file, .torrent.bak copies, and the same change for those torrents already in the client.
    Only trackers change — the info hash stays, the torrents are the same."""

    def __init__(self, win, folder: str = ""):
        super().__init__(win)
        from PySide6.QtWidgets import QTableWidget, QTableWidgetItem
        self.QTableWidgetItem = QTableWidgetItem
        _theme_title_bar(self)
        self.win = win
        self.plan: list[dict] = []
        self._off: set[str] = set()                      # files the user unticked — kept across re-scans
        self.setWindowTitle(t("ft_title"))
        self.setMinimumSize(980, 640)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(10)
        outer.addWidget(_blue_banner(t("ft_title"), t("ft_banner"), "fa6s.folder-tree"))
        card, form = _blue_card(t("ft_card"), "fa6s.right-left")
        outer.addWidget(card)
        row = QHBoxLayout()
        self.folder = QLineEdit(folder)
        self.folder.setPlaceholderText(t("ft_folder_ph"))
        pick = QPushButton(t("ft_pick"))
        pick.setIcon(icon("fa6s.folder-open", "primary"))
        pick.clicked.connect(self._pick)
        self.sub = QCheckBox(t("ft_sub"))
        self.sub.setChecked(True)
        row.addWidget(self.folder, 1)
        row.addWidget(pick)
        row.addWidget(self.sub)
        form.addRow(t("ft_folder"), row)
        g = QHBoxLayout()
        self.find = QLineEdit()
        self.find.setPlaceholderText(t("ft_find_ph"))
        self.repl = QLineEdit()
        self.repl.setPlaceholderText(t("ft_repl_ph"))
        self.mode = QComboBox()
        for m in ("part", "full", "domain", "regex"):
            self.mode.addItem(t("ft_mode_" + m), m)
        g.addWidget(self.find, 2)
        g.addWidget(QLabel("→"))
        g.addWidget(self.repl, 2)
        g.addWidget(self.mode, 1)
        form.addRow(t("ft_what"), g)
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["", t("ft_file"), t("ft_was"), t("ft_will")])
        self.tbl.verticalHeader().hide()
        self.tbl.setShowGrid(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.setColumnWidth(0, 30)
        self.tbl.setColumnWidth(2, 320)
        self.tbl.setColumnWidth(3, 320)
        outer.addWidget(self.tbl, 1)
        opts = QHBoxLayout()
        self.bak = QCheckBox(t("ft_bak"))
        self.bak.setChecked(True)
        self.client = QCheckBox(t("ft_client"))
        self.client.setChecked(True)
        self.all_btn = QPushButton(icon("fa6s.square-check", "primary"), t("ft_all"))
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn = QPushButton(icon("fa6s.square-minus", "secondary"), t("ft_none"))
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        opts.addWidget(self.all_btn)
        opts.addWidget(self.none_btn)
        opts.addSpacing(12)
        opts.addWidget(self.bak)
        opts.addWidget(self.client)
        opts.addStretch()
        outer.addLayout(opts)
        bot = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.RichText)
        bot.addWidget(self.summary, 1)
        cancel = QPushButton(t("cancel"))
        cancel.clicked.connect(self.reject)
        self.go = QPushButton(t("ft_go", 0))
        self.go.setObjectName("primary")
        self.go.setEnabled(False)
        self.go.clicked.connect(self._apply)
        bot.addWidget(cancel)
        bot.addWidget(self.go)
        outer.addLayout(bot)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._refresh)
        for w in (self.folder, self.find, self.repl):
            w.textChanged.connect(lambda *_: self._timer.start())
        self.mode.currentIndexChanged.connect(lambda *_: self._timer.start())
        self.sub.toggled.connect(lambda *_: self._timer.start())
        self.tbl.itemChanged.connect(self._item_changed)
        self._pressed = None                             # (row, state) at mouse press — to tell a box hit from a miss
        self.tbl.viewport().installEventFilter(self)      # press and double-click both (pressed() skips the latter)
        self.tbl.cellClicked.connect(self._cell_clicked)
        self.tbl.horizontalHeader().sectionClicked.connect(self._header_clicked)
        self._refresh()

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, t("ft_pick"), self.folder.text() or
                                             self.win.cfg.get("last_open_dir") or os.path.expanduser("~"))
        if d:
            self.folder.setText(d)

    def _refresh(self):
        from . import tedit
        folder = self.folder.text().strip()
        paths = tedit.folder_torrents(folder, self.sub.isChecked()) if folder and os.path.isdir(folder) else []
        self.plan = tedit.plan_folder(paths, self.find.text(), self.repl.text(), self.mode.currentData())
        keys = set(self.win.engine.handles)              # a client torrent's key is its v1 (or v2) hash
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(len(self.plan))
        green = QColor(C["success_text"] if theme.current_name == "dark" else C["success"])
        gray = QColor(C["secondary"])
        for r, it in enumerate(self.plan):
            ck = self.QTableWidgetItem()
            if not it["error"]:                          # every readable file can be ticked: ticked = "change here",
                ck.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)   # only matches are written
                ck.setCheckState(Qt.Unchecked if it["path"] in self._off else Qt.Checked)
            else:                                        # an unreadable file gets no box
                ck.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.tbl.setItem(r, 0, ck)
            name = os.path.relpath(it["path"], folder) if folder else it["path"]
            f = self.QTableWidgetItem(name)
            f.setIcon(icon("fa6s.file", "primary" if it["hit"] else "secondary"))
            f.setToolTip(it["path"])
            it["key"] = ""
            if it["tf"] is not None:
                h1, h2 = it["tf"].old_hashes()
                it["key"] = h1 if h1 in keys else h2 if h2 in keys else ""
                if it["key"]:
                    f.setText(name + "   ·  " + t("ft_in_client"))
            self.tbl.setItem(r, 1, f)
            if it["error"]:
                a = self.QTableWidgetItem(t("ft_bad", it["error"]))
                a.setForeground(QColor(C["danger"]))
                self.tbl.setItem(r, 2, a)
                self.tbl.setItem(r, 3, self.QTableWidgetItem(""))
                continue
            changed_old = [u for u in it["old"] if u not in it["new"]] or it["old"][:1]
            changed_new = [u for u in it["new"] if u not in it["old"]]
            a = self.QTableWidgetItem("\n".join(changed_old) or "—")
            a.setForeground(gray)
            a.setToolTip("\n".join(it["old"]))
            b = self.QTableWidgetItem("\n".join(changed_new) if it["hit"] else t("ft_same"))
            b.setForeground(green if it["hit"] else gray)
            b.setToolTip("\n".join(it["new"]))
            self.tbl.setItem(r, 2, a)
            self.tbl.setItem(r, 3, b)
        self.tbl.resizeRowsToContents()
        self.tbl.blockSignals(False)
        self._count()

    def _checkable(self, r: int):
        ck = self.tbl.item(r, 0)
        return ck if ck is not None and ck.flags() & Qt.ItemIsUserCheckable else None

    def _item_changed(self, item):
        if item.column() == 0 and item.flags() & Qt.ItemIsUserCheckable and item.row() < len(self.plan):
            path = self.plan[item.row()]["path"]
            if item.checkState() == Qt.Checked:
                self._off.discard(path)
            else:
                self._off.add(path)
        self._count()

    def eventFilter(self, obj, ev):
        if obj is self.tbl.viewport() and ev.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            r = self.tbl.indexAt(ev.position().toPoint()).row()
            ck = self._checkable(r) if r >= 0 else None
            self._pressed = (r, ck.checkState()) if ck is not None else None
        return super().eventFilter(obj, ev)

    def _cell_clicked(self, r: int, c: int):
        """A click anywhere on a matching row ticks / unticks it. On the box itself Qt has already toggled it,
        so column 0 is toggled here only when the click missed the small indicator."""
        ck = self._checkable(r)
        if ck is None:
            return
        if c == 0 and not (self._pressed and self._pressed[0] == r and self._pressed[1] == ck.checkState()):
            return
        ck.setCheckState(Qt.Unchecked if ck.checkState() == Qt.Checked else Qt.Checked)

    def _header_clicked(self, c: int):
        if c == 0:
            boxes = [self._checkable(r) for r in range(self.tbl.rowCount())]
            boxes = [b for b in boxes if b is not None]
            self._check_all(not all(b.checkState() == Qt.Checked for b in boxes))

    def _check_all(self, on: bool):
        self.tbl.blockSignals(True)
        for r in range(self.tbl.rowCount()):
            ck = self._checkable(r)
            if ck is not None:
                ck.setCheckState(Qt.Checked if on else Qt.Unchecked)
                (self._off.discard if on else self._off.add)(self.plan[r]["path"])
        self.tbl.blockSignals(False)
        self._count()

    def _chosen(self) -> list[dict]:
        return [it for r, it in enumerate(self.plan)
                if it["hit"] and self.tbl.item(r, 0) is not None and self.tbl.item(r, 0).checkState() == Qt.Checked]

    def _count(self):
        ch = self._chosen()
        hits = sum(1 for it in self.plan if it["hit"])
        boxes = [self._checkable(r) for r in range(self.tbl.rowCount())]
        boxes = [b for b in boxes if b is not None]
        ticked = sum(1 for b in boxes if b.checkState() == Qt.Checked)
        in_client = sum(1 for it in ch if it.get("key"))
        txt = t("ft_summary", len(self.plan), hits, in_client) + " · " + t("ft_ticked", ticked)
        if self.plan and not self.find.text().strip():
            txt += f' · <span style="color:{C["secondary"]}">{t("ft_hint")}</span>'
        self.summary.setText(txt)
        self.all_btn.setEnabled(ticked < len(boxes))
        self.none_btn.setEnabled(ticked > 0)
        self.go.setText(t("ft_go", len(ch)))
        self.go.setEnabled(bool(ch))

    def _apply(self):
        from . import tedit
        ch = self._chosen()
        done, errors, client = 0, [], 0
        find, repl, mode = self.find.text(), self.repl.text(), self.mode.currentData()
        for it in ch:
            try:
                tedit.apply_item(it, backup=self.bak.isChecked())
                done += 1
            except Exception as e:
                errors.append(f"{os.path.basename(it['path'])}: {e}")
                continue
            if self.client.isChecked() and it.get("key"):
                tiers: dict[int, list[str]] = {}
                for u, tier in self.win.engine.trackers_raw(it["key"]):
                    tiers.setdefault(tier, []).append(u)
                old = [tiers[k] for k in sorted(tiers)]
                new = tedit.replace_tiers(old, find, repl, mode)
                if new != old:
                    self.win.engine.set_trackers(it["key"], [(u, i) for i, tier in enumerate(new) for u in tier])
                    self.win.engine.reannounce(it["key"])
                    client += 1
        msg = t("ft_done", done, client)
        self.win.log_event("tracker", msg + f": «{find}» → «{repl}» ({self.folder.text()})")
        if errors:
            msg += "\n\n" + "\n".join(errors[:8])
        QMessageBox.information(self, t("ft_title"), msg)
        self.win.cfg["last_open_dir"] = self.folder.text()
        self.accept()


def _hint_label(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color: {C['secondary']}; font-size: 8.5pt;")
    return lab


class AboutDialog(QDialog):
    """About: logo, version, components, license, links, 'Check for updates'."""
    REPO = "https://github.com/Ruf790/artcore-torrent-client"
    CREDITS = (("Qt 6 / PySide6", "LGPL v3"), ("libtorrent-rasterbar", "BSD 3-Clause"), ("Python", "PSF"),
               ("QtAwesome · Font Awesome Free", "MIT · CC BY 4.0 / OFL"), ("Oswald", "SIL OFL 1.1"),
               ("flag-icons", "MIT"), ("psutil", "BSD 3-Clause"), ("maxminddb", "Apache 2.0"),
               ("windows-toasts", "Apache 2.0"), ("DB-IP IP to Country Lite", "CC BY 4.0"),
               ("PyInstaller · Inno Setup", "GPL v2 + exception · Inno Setup License"))

    def __init__(self, parent=None):
        super().__init__(parent)
        import libtorrent as lt
        import PySide6
        from PySide6.QtCore import qVersion
        _theme_title_bar(self)
        self.setWindowTitle(t("about"))
        self.setWindowIcon(app_icon())
        self.setMinimumWidth(560)
        self.main = parent
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(18)
        logo = QLabel()
        logo.setPixmap(app_icon(256).pixmap(84, 84))
        head.addWidget(logo, 0, Qt.AlignTop)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel(APP_TITLE)
        title.setStyleSheet(f'font-family:"{theme.TITLE_FONT}"; font-size: 22pt; font-weight: 600; color:{C["emphasis"]};')
        tcol.addWidget(title)
        ver = QLabel(t("ab_version", VERSION) + (f"  ·  {t('meta_portable')}" if config.is_portable() else ""))
        ver.setStyleSheet(f"font-size: 11pt; font-weight: 600; color:{C['primary']};")
        tcol.addWidget(ver)
        sub = QLabel(t("ab_tagline")); sub.setObjectName("meta"); sub.setWordWrap(True)
        tcol.addWidget(sub)
        tcol.addStretch()
        head.addLayout(tcol, 1)
        lay.addLayout(head)

        self.info = [
            (t("ab_lt"), lt.__version__),
            ("Qt / PySide6", f"{qVersion()} / {PySide6.__version__}"),
            ("Python", platform.python_version()),
            (t("ab_os"), f"{platform.system()} {platform.release()} ({platform.machine()})"),
            (t("ab_data"), config.data_dir()),
        ]
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        for r, (k, v) in enumerate(self.info):
            lab = QLabel(k); lab.setObjectName("rowLbl")
            val = QLabel(v); val.setObjectName("rowVal"); val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(lab, r, 0)
            grid.addWidget(val, r, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)

        def link(url, text):
            return f'<a href="{url}" style="color:{C["primary"]}; text-decoration:none">{text}</a>'
        lic = QLabel(t("ab_license", link(self.REPO + "/blob/main/LICENSE", "GNU LGPL v3")))
        lic.setTextFormat(Qt.RichText); lic.setOpenExternalLinks(True); lic.setWordWrap(True)
        lay.addWidget(lic)
        links = QLabel("  ·  ".join((link(self.REPO, "GitHub"), link(self.REPO + "/releases", t("ab_releases")),
                                     link(self.REPO + "/issues", t("ab_issues")))))
        links.setTextFormat(Qt.RichText); links.setOpenExternalLinks(True)
        lay.addWidget(links)

        lay.addWidget(_section(t("ab_components"), "fa6s.cubes", "orange"))
        comp = QGridLayout()
        comp.setHorizontalSpacing(16)
        comp.setVerticalSpacing(2)
        for r, (name, licn) in enumerate(self.CREDITS):
            a = QLabel(name); a.setObjectName("rowVal")
            b = QLabel(licn); b.setObjectName("meta")
            comp.addWidget(a, r, 0)
            comp.addWidget(b, r, 1)
        comp.setColumnStretch(1, 1)
        lay.addLayout(comp)
        note = QLabel(t("ab_third")); note.setObjectName("meta"); note.setWordWrap(True)
        lay.addWidget(note)
        copy = QLabel("© 2026 Ruffneck"); copy.setObjectName("meta")
        lay.addWidget(copy)

        btns = QHBoxLayout()
        upd = QPushButton(icon("fa6s.rotate"), t("ab_check"))
        upd.clicked.connect(self._check)
        cp = QPushButton(icon("fa6s.copy"), t("ab_copy"))
        cp.clicked.connect(self._copy)
        close = QPushButton(t("close"))
        close.setObjectName("primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        kb = QPushButton(icon("fa6s.keyboard"), t("kb_title"))
        kb.clicked.connect(self._keys)
        btns.addWidget(upd)
        btns.addWidget(cp)
        btns.addWidget(kb)
        btns.addStretch()
        btns.addWidget(close)
        lay.addLayout(btns)

    def _keys(self):
        from .panels import ShortcutsDialog
        ShortcutsDialog(self).exec()

    def _check(self):
        if self.main is not None and hasattr(self.main, "check_updates"):
            self.accept()
            self.main.check_updates(manual=True)

    def _copy(self):
        """Versions for a bug report."""
        lines = [f"{APP_TITLE} {VERSION}"] + [f"{k}: {v}" for k, v in self.info if k != t("ab_data")]
        QGuiApplication.clipboard().setText("\n".join(lines))


class UpdateDialog(QDialog):
    """Release notes + download & silent install of the new Setup.exe."""
    progress = Signal(int, int)
    finished_dl = Signal(str, str)        # path, error

    def __init__(self, info: dict, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QProgressBar, QTextBrowser
        from . import updater
        _theme_title_bar(self)
        self.info, self.updater, self.path = info, updater, ""
        self.setWindowTitle(t("upd_title"))
        self.resize(620, 460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 16)
        lay.addWidget(_section(t("upd_available", info["version"])))
        lab = QLabel(t("upd_text", info["version"], VERSION)); lab.setObjectName("meta")
        lay.addWidget(lab)
        notes = QTextBrowser()
        notes.setOpenExternalLinks(True)
        notes.setMarkdown(info.get("notes") or "")
        lay.addWidget(notes, 1)
        self.bar = QProgressBar(); self.bar.hide()
        lay.addWidget(self.bar)
        self.note = QLabel(t("upd_restart")); self.note.setObjectName("meta"); self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.bb = QDialogButtonBox()
        self.can_install = updater.can_self_update() and bool(info.get("url"))
        self.go = self.bb.addButton(t("upd_install" if self.can_install else "upd_page"), QDialogButtonBox.AcceptRole)
        self.go.setObjectName("primary")
        self.bb.addButton(t("upd_later"), QDialogButtonBox.RejectRole)
        self.bb.accepted.connect(self._go)
        self.bb.rejected.connect(self.reject)
        self.note.setVisible(self.can_install)
        lay.addWidget(self.bb)
        self.progress.connect(self._on_progress)
        self.finished_dl.connect(self._on_done)

    def _go(self):
        if not self.can_install:
            QDesktopServices.openUrl(QUrl(self.info["page"]))
            self.reject()
            return
        import threading
        self.go.setEnabled(False)
        self.bar.setRange(0, max(1, self.info.get("size", 0)))
        self.bar.show()

        def work():
            try:
                p = self.updater.download(self.info["url"], self.info.get("size", 0),
                                          lambda d, n: self.progress.emit(d, n))
                self.finished_dl.emit(p, "")
            except Exception as e:
                self.finished_dl.emit("", str(e))
        threading.Thread(target=work, daemon=True).start()

    def _on_progress(self, done, total):
        if total:
            self.bar.setMaximum(total)
        self.bar.setValue(min(done, self.bar.maximum()))
        self.bar.setFormat(t("upd_downloading", fmt_size(done), fmt_size(total or done)))

    def _on_done(self, path, err):
        if err:
            self.go.setEnabled(True)
            QMessageBox.warning(self, t("upd_title"), err)
            return
        self.path = path
        self.accept()


# ============================================================
#  Main window
# ============================================================

class MainWindow(clean.CleanMixin, QMainWindow):
    _c_name = C_NAME

    def __init__(self, engine: Engine, cfg: dict):
        super().__init__()
        self.engine = engine
        self.cfg = cfg
        Kpi.mode = cfg.get("kpi_mode", "line")
        ProgressDelegate.style = cfg.get("progress_style", "classic")
        TorrentModel.name_icon = cfg.get("name_icon", "state")
        self._quitting = False
        self._themed: list[tuple] = []        # (setter, icon name, colour key) for re-theming
        self._session_ending = False
        self.toasts = ToastHost(self)
        QGuiApplication.instance().commitDataRequest.connect(self._on_session_end)
        self.taskbar = winint.Taskbar()
        self._tb_state = None
        self._awake = None
        self.mini: MiniWidget | None = None
        self.after_done = "none"                 # sleep | hibernate | shutdown, one-shot
        self._had_dl = False
        self._countdown = None
        self._session_up0 = engine.ses.status().total_payload_upload
        self._session_down0 = engine.ses.status().total_payload_download
        self._port_busy = False
        self._port_result = None
        self._port_cbs: list = []
        self._sched_state: bool | None = None   # None = not applied yet
        self._alt_state: bool | None = None

        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(app_icon())
        self.resize(1200, 780)
        # Mica (Windows 11 style): the window must be translucent from the start, before its handle exists
        if theme.mica_wanted and theme.current_style == "fluent":
            self.setAttribute(Qt.WA_TranslucentBackground)
            theme.mica_window = True
            theme.apply(QApplication.instance(), cfg.get("theme", "system"), cfg.get("ui_style", "soft"))
        self.setMinimumSize(1060, 600)
        self.setAcceptDrops(True)
        self.rss_manager = rss.RssManager(self)

        page = QWidget(); page.setObjectName("page")
        outer = QHBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(page)
        self.main_box = QWidget(); self.main_box.setObjectName("mainBox")
        self.main_box.setAttribute(Qt.WA_StyledBackground, True)
        self.side_split = QSplitter(Qt.Horizontal)          # the filter column of the Clean look | everything else
        self.side_split.setChildrenCollapsible(False)
        self.side_split.setHandleWidth(1)
        self.side_split.addWidget(self._build_clean_side())
        self.side_split.addWidget(self.main_box)
        self.side_split.setStretchFactor(0, 0)
        self.side_split.setStretchFactor(1, 1)
        self.side_split.setSizes([214, 1000])
        outer.addWidget(self.side_split)
        root = QVBoxLayout(self.main_box)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(12)
        self._main_lay = root

        self.head_card = self._build_header()
        self._pill_at = self.head_card.layout().indexOf(self.update_pill)
        root.addWidget(self.head_card)
        root.addLayout(self._build_actions())
        root.addLayout(self._build_kpis())
        self.speed_strip = clean.SpeedStrip()
        self.speed_strip.hide()
        root.addWidget(self.speed_strip)

        split = QSplitter(Qt.Vertical)
        self.split = split
        self._handle = split.handleWidth()
        self._hdr_saved = {}
        self._clean_split = {}
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_list())
        self.details_box = self._build_details()
        self.details_box.setProperty("part", "details")
        split.addWidget(self.details_box)
        split.setSizes([470, 210])
        root.addWidget(split, 1)
        self._build_statusbar()
        self._build_shortcuts()
        self.main_box.installEventFilter(self)       # toolbar texts and the place of the details follow its width
        self._fetchers: list = []

        self._build_tray()
        from .notify import Notifier
        self.notifier = Notifier(theme.asset("icon.ico"))
        self.notifier.activated.connect(self.on_toast)
        self.restore_ui_state()
        self.geo = None
        self._ipf_result = None
        self.start_network_extras()
        self.refresh_category_combo()
        self.retheme()
        self._log_startup()
        self._ticks = 0
        self._update_result = None
        import time as _time
        from . import updater as _upd
        if self.cfg.get("check_updates", True) and _upd.can_self_update() \
                and _time.time() - self.cfg.get("last_update_check", 0) > self.UPDATE_EVERY / 2:
            self.check_updates()

        self._tr_bad: set[str] = set()          # torrents already toasted for a tracker error
        self._io_bad: set[str] = set()          # torrents already toasted for a disk / file error
        if self.cfg.get("mini_widget"):
            self.set_mini(True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.tick()

    # ── building blocks ────────────────────────────────────────
    def _typing(self) -> bool:
        """Focus is in a text field — plain keys (Enter, Space, F5 …) belong to it, not to the list."""
        from PySide6.QtWidgets import QAbstractSpinBox
        w = QApplication.focusWidget()
        return isinstance(w, (QLineEdit, QAbstractSpinBox)) or (isinstance(w, QComboBox) and w.isEditable())

    def _build_shortcuts(self):
        """Window-wide keys (the list itself never takes focus). See ShortcutsDialog for the list."""
        def key(seq, slot, plain=False):
            a = QAction(self)
            a.setShortcut(QKeySequence(seq))
            a.setShortcutContext(Qt.WindowShortcut)
            a.triggered.connect((lambda: None if self._typing() else slot()) if plain else slot)
            self.addAction(a)
        key("Ctrl+V", self.paste_items)
        key("Ctrl+S", lambda: self.start_selected())
        key("Ctrl+P", lambda: self._each(self.engine.pause))
        key("Ctrl+Shift+S", lambda: self._each(self.engine.stop))
        key("Ctrl+Shift+F", lambda: self._each(self.engine.force_start))
        key("Shift+Delete", lambda: self.remove_selected(with_files=True))
        key("Ctrl+R", self.recheck_selected)
        key("F5", lambda: self._each(self.engine.reannounce), plain=True)
        key("Ctrl+Shift+M", self.move_selected)
        key("Ctrl+M", self.copy_magnet)
        key("Ctrl+E", self.export_selected)
        key("Return", self.open_folder, plain=True)
        key("Enter", self.open_folder, plain=True)
        key("Alt+Return", self.properties_dialog)
        key("Ctrl+F", self.focus_search)
        key("F3", self.file_search)
        key("Ctrl+Shift+E", self.export_list)
        key("Ctrl+Shift+T", self.torrent_editor)
        key("Ctrl+Shift+D", self.leftovers_dialog)
        key("Ctrl+Shift+R", lambda: self.folder_trackers())
        key("Escape", self.escape)
        key("Ctrl+B", lambda: self.set_sidebar(not self.sidebar.isVisible()))
        key("F4", lambda: self.set_details(self.details_box.isHidden()) if theme.current_style != "material" else None)
        key("Ctrl+Shift+L", lambda: self.set_compact(not ProgressDelegate.compact))
        key("Ctrl+Shift+G", lambda: self.set_grid(not GridTableView.grid))
        key("Ctrl+I", self.stats_window)
        key("Ctrl+H", self.history_dialog)
        key("Ctrl+,", self.settings_dialog)
        key("Ctrl+/", self.shortcuts_dialog)
        key("Ctrl+Q", self.request_quit)

    def set_compact(self, on: bool):
        """Compact list: 26 px rows instead of 38 — about half as many torrents again on screen."""
        self.cfg["compact_list"] = on
        ProgressDelegate.compact = on
        self.table.verticalHeader().setDefaultSectionSize(self._row_height())
        self.compact_btn.setChecked(on)
        self.table.viewport().update()

    def bans_dialog(self):
        from .panels import BansDialog
        BansDialog(self.engine, self.geo, self).exec()
        self.tick()

    def file_search(self):
        """F3: find files across all torrents. Non-modal, so it can stay open while browsing."""
        from .panels import FileSearchDialog
        dlg = getattr(self, "_fsearch", None)
        if dlg is None:
            dlg = self._fsearch = FileSearchDialog(self.engine, self)
            dlg.locate.connect(self.locate_file)
        dlg.show(); dlg.raise_(); dlg.activateWindow()
        dlg.q.setFocus(); dlg.q.selectAll()

    def leftovers_dialog(self):
        """Files in the download folders that no torrent needs."""
        from .leftdlg import LeftoversDialog
        LeftoversDialog(self.engine, self.cfg, self).exec()
        config.save(self.cfg)
        self.tick()

    def view_file(self, key: str, idx: int):
        """NFO, texts and pictures of a torrent right in the client; ← / → for its other ones."""
        from .viewer import ViewerDialog, can_view
        ready = [(f["path"], self.engine.abs_file_path(key, f["index"]), f["index"])
                 for f in self.engine.files(key) if f["progress"] >= 1 and can_view(f["path"])]
        ready = [f for f in ready if os.path.isfile(f[1])]
        at = next((n for n, f in enumerate(ready) if f[2] == idx), None)
        if at is not None:
            ViewerDialog([(n, p) for n, p, _ in ready], at, self).exec()

    def can_view_file(self, key: str, idx: int) -> bool:
        from .viewer import can_view
        path = self.engine.abs_file_path(key, idx)
        return bool(path) and can_view(path) and os.path.isfile(path) \
            and any(f["index"] == idx and f["progress"] >= 1 for f in self.engine.files(key))

    def locate_file(self, key: str, index: int):
        """Select the torrent in the list (dropping filters that hide it) and show the file in "Files"."""
        def find() -> int:
            for i in range(self.proxy.rowCount()):
                if _row_of(self.proxy.index(i, 0)).key == key:
                    return i
            return -1
        i = find()
        if i < 0 and self.search.text():
            self.search.clear()
            i = find()
        if i < 0:
            self.set_sidebar(bool(self.cfg.get("sidebar")))     # resets status / category / tag / tracker
            i = find()
        if i < 0:
            return
        self.table.clearSelection()
        self.table.selectRow(i)
        self.table.scrollTo(self.proxy.index(i, 0), QAbstractItemView.PositionAtCenter)
        self.tabs.setCurrentWidget(self.files_tbl)
        self.refresh_files(key)
        self.files_tbl.reveal(index)

    def reveal_incomplete(self, path: str):
        """Double-click on "name.!ac" in Explorer: select its torrent and the file in "Files"."""
        self.show_normal()
        hit = self.engine.find_incomplete(path)
        if hit is None:
            QMessageBox.information(self, APP_TITLE, t("ac_unknown", os.path.basename(path)))
            return
        self.locate_file(*hit)

    def export_list(self):
        """The torrent list as it is shown (filter + sort order) → Excel (.xlsx) or CSV."""
        from . import export
        rows = [_row_of(self.proxy.index(i, 0)) for i in range(self.proxy.rowCount())]
        sel = set(self.selected_keys())
        if len(sel) > 1:
            rows = [r for r in rows if r.key in sel]
        if not rows:
            return
        last = self.cfg.get("last_export_dir") or os.path.expanduser("~")
        name = f"{APP_TITLE.replace(' ', '_')}_{datetime.now():%Y-%m-%d}"
        flt = "Excel (*.xlsx);;CSV (*.csv)"
        path, chosen = QFileDialog.getSaveFileName(self, t("xl_title", len(rows)),
                                                   os.path.join(last, name + ".xlsx"), flt)
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".xlsx", ".csv"):
            ext = ".csv" if chosen.startswith("CSV") else ".xlsx"
            path += ext
        try:
            n = (export.write_csv if ext == ".csv" else export.write_xlsx)(path, rows, t)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, t("exp_failed", e))
            return
        self.cfg["last_export_dir"] = os.path.dirname(path)
        config.save(self.cfg)
        msg = t("xl_done", n, os.path.basename(path))
        self.log_event("torrent", msg)
        self.toast("success", t("xl_done_title"), msg,
                   on_click=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    def set_grid(self, on: bool):
        """BitComet-style grid in the torrent list."""
        self.cfg["list_grid"] = on
        GridTableView.grid = on
        config.save(self.cfg)
        self.table.viewport().update()

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def escape(self):
        if self.search.hasFocus() or self.search.text():
            self.search.clear()
            self.search.clearFocus()
        else:
            self.table.clearSelection()

    def shortcuts_dialog(self):
        from .panels import ShortcutsDialog
        ShortcutsDialog(self).exec()

    def stats_window(self):
        from .panels import StatsDialog
        w = getattr(self, "_stats_win", None)
        if w is None or not w.isVisible():
            self._stats_win = w = StatsDialog(self, self)
            w.setAttribute(Qt.WA_DeleteOnClose)
            w.destroyed.connect(lambda *_: setattr(self, "_stats_win", None))
            w.show()
        else:
            w.raise_()
            w.activateWindow()

    def _themed_icon(self, setter, name, key="secondary"):
        self._themed.append((setter, name, key))

    def _build_header(self) -> QFrame:
        h = card()
        h.setObjectName("headCard")
        lay = QHBoxLayout(h)
        lay.setContentsMargins(14, 8, 12, 8)
        lay.setSpacing(12)
        self.menu_btn = QToolButton()               # Material: opens the filter "drawer"
        self.menu_btn.setObjectName("iconBtn")
        self.menu_btn.setCursor(Qt.PointingHandCursor)
        self.menu_btn.setIconSize(QSize(22, 22))
        self.menu_btn.clicked.connect(lambda: self.set_sidebar(not self.sidebar.isVisible()))
        self._themed_icon(self.menu_btn.setIcon, "fa6s.bars", "head_ic")
        self.menu_btn.hide()
        lay.addWidget(self.menu_btn)
        self._build_sel_bar(h)
        self.head_icon = QLabel()
        self.head_icon.setObjectName("headIcon")
        self.head_icon.setFixedSize(42, 42)
        self.head_icon.setAlignment(Qt.AlignCenter)
        self._themed_icon(lambda ic: self.head_icon.setPixmap(ic.pixmap(24, 24)),
                          "fa6s.cloud-arrow-down", "head_logo")
        lay.addWidget(self.head_icon)

        col = QVBoxLayout(); col.setSpacing(0)
        title = QLabel(APP_TITLE); title.setObjectName("title")
        self.meta = QLabel(); self.meta.setObjectName("meta"); self.meta.setTextFormat(Qt.RichText)
        self.meta.linkActivated.connect(lambda link: self.bans_dialog() if link == "bans" else None)
        self.head_title = title
        col.addWidget(title)
        col.addWidget(self.meta)
        lay.addLayout(col)
        lay.addStretch()

        def ibtn(name, tip, slot):
            b = QToolButton(); b.setObjectName("iconBtn"); b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor); b.setIconSize(QSize(15, 15))
            b.clicked.connect(slot)
            self._themed_icon(b.setIcon, name, "head_ic")
            lay.addWidget(b)
            return b

        self.update_pill = QPushButton()
        self.update_pill.setObjectName("primary")
        self.update_pill.setCursor(Qt.PointingHandCursor)
        self.update_pill.clicked.connect(self.show_update)
        self.update_pill.hide()
        self._themed_icon(self.update_pill.setIcon, "fa6s.circle-arrow-up", C["fab_text"] if theme.current_style == "material" else "#ffffff")
        lay.addWidget(self.update_pill)
        self.power_pill = QPushButton()              # armed "when everything is downloaded" action
        self.power_pill.setObjectName("danger")
        self.power_pill.setCursor(Qt.PointingHandCursor)
        self.power_pill.setToolTip(t("pw_cancel_tip"))
        self.power_pill.clicked.connect(lambda: self.set_after_done("none"))
        self.power_pill.hide()
        self._themed_icon(self.power_pill.setIcon, "fa6s.power-off", "danger")
        lay.addWidget(self.power_pill)
        ibtn("fa6s.chart-column", t("sw_open"), self.stats_window)
        ibtn("fa6s.clock-rotate-left", t("hist_tip") + " (Ctrl+H)", self.history_dialog)
        ibtn("fa6s.file-import", t("imp_title"), self.import_dialog)
        ibtn("fa6s.file-pen", t("te_title") + " (Ctrl+Shift+T)", lambda: self.torrent_editor())
        ibtn("fa6s.broom", t("lo_title") + " (Ctrl+Shift+D)", self.leftovers_dialog)
        bk = QToolButton(); bk.setObjectName("iconBtn"); bk.setToolTip(t("bk_tip"))
        bk.setCursor(Qt.PointingHandCursor); bk.setIconSize(QSize(15, 15))
        bk.setPopupMode(QToolButton.InstantPopup)
        self._themed_icon(bk.setIcon, "fa6s.box-archive", "head_ic")
        bm = QMenu(bk)
        bm.addAction(icon("fa6s.floppy-disk", "primary"), t("bk_create"), self.backup_create)
        bm.addAction(icon("fa6s.rotate-left", "orange"), t("bk_restore"), self.backup_restore)
        bk.setMenu(bm)
        bk.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        lay.addWidget(bk)
        self.theme_btn = ibtn("fa6s.moon", t("theme_toggle"), self.toggle_theme)
        self.lang_btn = QToolButton()
        self.lang_btn.setObjectName("iconBtn")
        self.lang_btn.setToolTip(t("lang_tip"))
        self.lang_btn.setCursor(Qt.PointingHandCursor)
        self.lang_btn.setText("EN" if self.cfg.get("language") == "en" else "RU")
        self.lang_btn.setStyleSheet("font-weight: 700; font-size: 8pt;")
        self.lang_btn.setPopupMode(QToolButton.InstantPopup)
        lm = QMenu(self.lang_btn)
        for code, name, flag in (("ru", "Русский", "ru"), ("en", "English", "gb")):
            a = lm.addAction(widgets.flag_icon(flag) or QIcon(), name)
            a.setData(code)
            a.triggered.connect(lambda _=False, c=code: self.set_language(c))
        self.lang_btn.setMenu(lm)
        self._mark_lang()
        lay.addWidget(self.lang_btn)
        ibtn("fa6s.gear", t("settings"), self.settings_dialog)
        ibtn("fa6s.circle-info", t("about") + " (F1)", self.about_dialog)
        # the window's ✕ only hides it to the tray — a visible way to really quit
        qb = ibtn("fa6s.power-off", t("quit") + " (Ctrl+Q)", self.request_quit)
        self._themed_icon(qb.setIcon, "fa6s.power-off", "head_quit")
        a = QAction(self); a.setShortcut(QKeySequence("F1")); a.triggered.connect(self.about_dialog)
        self.addAction(a)
        a = QAction(self); a.setShortcut(QKeySequence("Ctrl+T"))
        a.triggered.connect(lambda: self.set_alt(not self.cfg.get("alt_on")))
        self.addAction(a)
        for seq, where in (("Ctrl+Shift+Up", "up"), ("Ctrl+Shift+Down", "down"),
                           ("Ctrl+Shift+Home", "top"), ("Ctrl+Shift+End", "bottom")):
            a = QAction(self); a.setShortcut(QKeySequence(seq))
            a.triggered.connect(lambda _=False, w=where: self.queue_move(w))
            self.addAction(a)
        return h

    def set_language(self, lang: str):
        """RU / EN: saved at once; the window is built in one language, so offer a restart."""
        if lang == self.cfg.get("language", "ru"):
            return
        self.cfg["language"] = lang
        config.save(self.cfg)
        self._mark_lang()
        self.ask_restart()

    def _mark_lang(self):
        """Current language in bold with a tick (a checkable action with an icon shows no tick)."""
        cur = self.cfg.get("language", "ru")
        self.lang_btn.setText("EN" if cur == "en" else "RU")
        for a in self.lang_btn.menu().actions():
            on = a.data() == cur
            a.setText(("Русский" if a.data() == "ru" else "English") + ("   ✓" if on else ""))
            f = a.font(); f.setBold(on); a.setFont(f)

    def ask_restart(self):
        from .swal import ask
        ok, _ = ask(self, "question", t("lang_restart_q"), "", ok=t("lang_restart_now"),
                    cancel=t("lang_restart_later"))
        if ok:
            self.quit(restart=True)

    def backup_create(self):
        """Everything in one .zip: settings, torrents, history, statistics, bans."""
        from . import backup
        out, _ = QFileDialog.getSaveFileName(
            self, t("bk_create"), os.path.join(self.cfg.get("last_backup_dir") or os.path.expanduser("~/Documents"),
                                               f"ArtCoreClient-backup-{datetime.now():%Y-%m-%d}.zip"), "ZIP (*.zip)")
        if not out:
            return
        if not out.lower().endswith(".zip"):
            out += ".zip"
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.engine.save_all(5.0)        # resume data of every torrent as it is right now
            self.engine._flush_stats()
            self.engine._save_opts()
            self.cfg["last_backup_dir"] = os.path.dirname(out)
            self.save_ui_state()             # also writes config.json
            m = backup.create(config.data_dir(), out, {"pc": platform.node()})
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_TITLE, t("bk_failed", e))
            return
        QApplication.restoreOverrideCursor()
        msg = t("bk_done", m["torrents"], fmt_size(os.path.getsize(out)), out)
        self.log_event("system", msg.replace("\n", " "))
        QMessageBox.information(self, t("bk_create"), msg)

    def backup_restore(self):
        from . import backup
        from .panels import RestoreDialog
        path, _ = QFileDialog.getOpenFileName(self, t("bk_restore"),
                                              self.cfg.get("last_backup_dir") or os.path.expanduser("~/Documents"),
                                              "ZIP (*.zip)")
        if not path:
            return
        try:
            m = backup.read_manifest(path)
        except Exception as e:
            QMessageBox.warning(self, APP_TITLE, t("bk_bad", e))
            return
        d = RestoreDialog(m, self)
        if not d.exec():
            return
        try:
            n = backup.stage(path, config.data_dir(), d.mapping(), keep_ui=self.cfg.get("ui_state"))
        except Exception as e:
            QMessageBox.warning(self, APP_TITLE, t("bk_failed", e))
            return
        self.log_event("system", t("bk_staged", n))
        QMessageBox.information(self, t("bk_restore"), t("bk_restart", n))
        self.quit(restart=True)

    def about_dialog(self):
        AboutDialog(self).exec()

    def history_dialog(self):
        from .history import HistoryDialog

        def restored(names):
            for n in names:
                self.log_event("torrent", t("hist_restored", n))
            self.tick()
        HistoryDialog(self.engine, self, on_restored=restored).exec()

    # ── status bar ─────────────────────────────────────────────
    def _build_statusbar(self):
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.sb_note = QLabel()                  # Clean look: what the hidden header would warn about (VPN, limits…)
        self.sb_note.setObjectName("sbNote")
        self.sb_note.setTextFormat(Qt.RichText)
        self.sb_note.linkActivated.connect(lambda link: self.bans_dialog() if link == "bans" else None)
        self.sb_note.hide()
        sb.addWidget(self.sb_note)

        def item(name, colour, tip, slot=None):
            b = QToolButton()
            b.setObjectName("sbItem")
            b.setAutoRaise(True)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setIconSize(QSize(14, 14))
            b.setToolTip(tip)
            if slot:
                b.setCursor(Qt.PointingHandCursor)
                b.clicked.connect(slot)
            if name:                         # ArtCore Red: white icons on the dark red status bar
                self._themed_icon(lambda ic, b=b, n=name: b.setIcon(
                    icon(n, "#ffffff") if theme.current_style == "red" else ic), name, colour)
            sb.addPermanentWidget(b)
            return b
        self.sb_dht = item("fa6s.diagram-project", "info", t("sb_dht_tip"))
        self.sb_port = item("", "", t("sb_port_tip"), lambda: self.check_port())
        self.sb_ip = item("fa6s.earth-europe", "info", t("sb_ip_tip"))
        self.sb_alt = item("mdi6.tortoise", "secondary", "", lambda: self.set_alt(not self.cfg.get("alt_on")))
        self._update_alt_ui()
        self.sb_speed = item("fa6s.gauge-high", "primary", t("sb_speed_tip"))
        self.sb_session = item("fa6s.right-left", "secondary", t("sb_session_tip"))
        self._sb_port_state = None

    def _tick_statusbar(self, st, down: int, up: int):
        port = self.engine.ses.listen_port()
        self.sb_dht.setText(t("sb_dht", st.dht_nodes) if self.cfg.get("dht") else t("sb_dht_off"))
        ps = "checking" if self._port_busy else self.engine.port_state()
        if (ps, port) != self._sb_port_state:
            self._sb_port_state = (ps, port)
            name, col = {"open": ("fa6s.circle-check", "success"), "closed": ("fa6s.circle-xmark", "danger"),
                         "checking": ("fa6s.spinner", "secondary")}.get(ps, ("fa6s.circle-question", "warning"))
            self.sb_port.setIcon(icon(name, col))
            self.sb_port.setText(t("sb_port_" + (ps if ps in ("open", "closed") else "unknown"), port))
            pc = self.engine.port_check
            tip = (t("port_open", port) if ps == "open" else t("port_closed", port) if ps == "closed"
                   else t("port_checking", port) if ps == "checking"
                   else t("port_fail", pc["error"]) if pc.get("error") and pc.get("port") == port
                   else t("port_unknown", port))
            self.sb_port.setToolTip(tip + "\n\n" + t("sb_port_tip"))
        ip = self.engine.wan_ip
        self.sb_ip.setText(t("sb_ip", ip) if ip else t("sb_ip_wait"))
        self.sb_speed.setText(f"↓ {fmt_size(down)}/s   ↑ {fmt_size(up)}/s")
        self.sb_session.setText(t("sb_session", fmt_size(max(0, st.total_payload_download - self._session_down0)),
                                  fmt_size(max(0, st.total_payload_upload - self._session_up0))))

    # ── port check ─────────────────────────────────────────────
    def check_port(self, done=None):
        """Ask an outside service whether our port is reachable; done(result) runs on the UI thread."""
        if done:
            self._port_cbs.append(done)
        if self._port_busy:
            return
        self._port_busy = True
        self._sb_port_state = None
        import threading

        def work():
            try:
                self._port_result = self.engine.check_port()
            except Exception as e:
                self._port_result = {"port": 0, "open": None, "ip": "", "error": str(e)}
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def port_text(res: dict) -> str:
        if res.get("open") is None:
            return t("port_fail", res.get("error") or "?")
        return t("port_open" if res["open"] else "port_closed", res.get("port"))

    def _handle_port_result(self):
        res, self._port_result = self._port_result, None
        self._port_busy = False
        self._sb_port_state = None
        text = self.port_text(res)
        self.log_event("network" if res.get("open") else "error", text)
        self.statusBar().showMessage(text, 15000)
        cbs, self._port_cbs = self._port_cbs, []
        for cb in cbs:
            try:
                cb(res)
            except RuntimeError:            # the dialog that asked is already closed
                pass

    def _build_actions(self) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setSpacing(6)

        def btn(key, name, slot, obj="", color="body", shortcut=None):
            b = QPushButton(t(key))
            if obj:
                b.setObjectName(obj)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            self._themed_icon(b.setIcon, name, (C["fab_text"] if theme.current_style == "material" else "#ffffff") if obj == "primary" else color)
            if shortcut:
                a = QAction(self); a.setShortcut(QKeySequence(shortcut)); a.triggered.connect(slot)
                self.addAction(a)
            lay.addWidget(b)
            return b

        b_add = btn("add_torrent", "fa6s.plus", self.add_torrent_dialog, "primary", shortcut="Ctrl+O")
        b_url = btn("add_magnet", "fa6s.magnet", self.add_magnet_dialog, color="ic_magnet", shortcut="Ctrl+U")
        b_new = btn("create_torrent", "fa6s.file-circle-plus", self.create_torrent_dialog, color="ic_create", shortcut="Ctrl+N")
        lay.addWidget(vsep())
        b_start = b = btn("start", "fa6s.play", lambda: self.start_selected(all_if_none=True), color="success")
        b.setToolTip(t("start_tip"))
        b_pause = b = btn("pause", "fa6s.pause", lambda: self._each(self.engine.pause, all_if_none=True), color="secondary")
        b.setToolTip(t("pause_tip"))
        b_stop = b = btn("stop", "fa6s.stop", lambda: self._each(self.engine.stop, all_if_none=True), color="danger")
        b.setToolTip(t("stop_tip"))
        a = QAction(self); a.setShortcut(QKeySequence.SelectAll); a.triggered.connect(self.select_all)
        self.addAction(a)
        b_del = btn("remove", "fa6s.trash-can", self.remove_selected, "danger", color="danger", shortcut="Delete")
        lay.addWidget(vsep())
        # queue order, like BitComet's Up / Down (shortcuts are set up with the Queue menu)
        self.q_up = btn("tb_up", "fa6s.circle-arrow-up", lambda: self.queue_move("up"), color="primary")
        self.q_up.setToolTip(t("tb_up_tip"))
        self.q_down = btn("tb_down", "fa6s.circle-arrow-down", lambda: self.queue_move("down"), color="primary")
        self.q_down.setToolTip(t("tb_down_tip"))
        for b in (self.q_up, self.q_down):
            b.setEnabled(False)
        # a narrow window: these give up their text one group after another, the icon and the tip stay
        self._tb_groups = [(self.q_up, self.q_down), (b_url, b_new), (b_start, b_pause, b_stop, b_del), (b_add,)]
        self._tb_text = {b: b.text() for g in self._tb_groups for b in g}
        for b, text in self._tb_text.items():
            b.setAccessibleName(text)
            if not b.toolTip():
                b.setToolTip(text)
        lay.addStretch()

        self.sb_btn = QToolButton()
        self.sb_btn.setObjectName("iconBtn")
        self.sb_btn.setCheckable(True)
        self.sb_btn.setToolTip(t("sb_toggle_tip"))
        self.sb_btn.setCursor(Qt.PointingHandCursor)
        self.sb_btn.setIconSize(QSize(15, 15))
        self.sb_btn.clicked.connect(lambda on: self.set_sidebar(on))
        self._themed_icon(self.sb_btn.setIcon, "fa6s.table-columns", "tool_ic")
        lay.addWidget(self.sb_btn)
        self.compact_btn = QToolButton()
        self.compact_btn.setObjectName("iconBtn")
        self.compact_btn.setCheckable(True)
        self.compact_btn.setToolTip(t("compact_tip"))
        self.compact_btn.setCursor(Qt.PointingHandCursor)
        self.compact_btn.setIconSize(QSize(15, 15))
        self.compact_btn.clicked.connect(lambda on: self.set_compact(on))
        self._themed_icon(self.compact_btn.setIcon, "fa6s.bars", "tool_ic")
        lay.addWidget(self.compact_btn)
        self.det_btn = QToolButton()
        self.det_btn.setObjectName("iconBtn")
        self.det_btn.setCheckable(True)
        self.det_btn.setToolTip(t("det_tip"))
        self.det_btn.setCursor(Qt.PointingHandCursor)
        self.det_btn.setIconSize(QSize(15, 15))
        self.det_btn.clicked.connect(lambda on: self.set_details(on))
        self._themed_icon(self.det_btn.setIcon, "fa6s.window-maximize", "tool_ic")
        lay.addWidget(self.det_btn)

        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText(t("search_ph2"))
        self.search.setToolTip(t("kb_search") + " (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search_act = self.search.addAction(QIcon(), QLineEdit.LeadingPosition)
        self._themed_icon(self.search_act.setIcon, "fa6s.magnifying-glass")
        self.search.setFixedWidth(230)
        self.search.textChanged.connect(lambda s: self.proxy.set_filter(text=s))
        lay.addWidget(self.search)
        self.fs_btn = QToolButton()
        self.fs_btn.setObjectName("iconBtn")
        self.fs_btn.setToolTip(t("fs_title") + " (F3)")
        self.fs_btn.setCursor(Qt.PointingHandCursor)
        self.fs_btn.setIconSize(QSize(15, 15))
        self.fs_btn.clicked.connect(self.file_search)
        self._themed_icon(self.fs_btn.setIcon, "fa6s.file-circle-question", "tool_ic")
        lay.addWidget(self.fs_btn)
        self.xl_btn = QToolButton()
        self.xl_btn.setObjectName("iconBtn")
        self.xl_btn.setToolTip(t("xl_menu") + " (Ctrl+Shift+E)")
        self.xl_btn.setCursor(Qt.PointingHandCursor)
        self.xl_btn.setIconSize(QSize(15, 15))
        self.xl_btn.clicked.connect(self.export_list)
        self._themed_icon(self.xl_btn.setIcon, "fa6s.file-excel", "tool_ic")
        lay.addWidget(self.xl_btn)
        self.sort_btn = QToolButton()          # Material: sorting (the table header is hidden there)
        self.sort_btn.setObjectName("iconBtn")
        self.sort_btn.setCursor(Qt.PointingHandCursor)
        self.sort_btn.setIconSize(QSize(18, 18))
        self.sort_btn.setToolTip(t("material_sort"))
        self.sort_btn.setPopupMode(QToolButton.InstantPopup)
        self._themed_icon(self.sort_btn.setIcon, "fa6s.arrow-down-wide-short", "tool_ic")
        self._build_sort_menu()
        self.sort_btn.hide()
        lay.addWidget(self.sort_btn)
        self.link_btn = QToolButton()          # Material: add by link (magnet / URL)
        self.link_btn.setObjectName("iconBtn")
        self.link_btn.setCursor(Qt.PointingHandCursor)
        self.link_btn.setIconSize(QSize(18, 18))
        self.link_btn.setToolTip(t("material_add_link"))
        self.link_btn.clicked.connect(self.add_magnet_dialog)
        self._themed_icon(self.link_btn.setIcon, "fa6s.link", "tool_ic")
        self.link_btn.hide()
        lay.insertWidget(lay.indexOf(self.sort_btn), self.link_btn)
        self.rss_btn = QToolButton()           # Material: RSS feeds
        self.rss_btn.setObjectName("iconBtn")
        self.rss_btn.setCursor(Qt.PointingHandCursor)
        self.rss_btn.setIconSize(QSize(18, 18))
        self.rss_btn.setToolTip(t("rss_title"))
        self.rss_btn.clicked.connect(self.rss_dialog)
        self._themed_icon(self.rss_btn.setIcon, "fa6s.rss", "tool_ic")
        self.rss_btn.hide()
        lay.insertWidget(lay.indexOf(self.sort_btn), self.rss_btn)
        self.more_btn = QToolButton()          # Material: the rest of the toolbar lives in this menu
        self.more_btn.setObjectName("iconBtn")
        self.more_btn.setCursor(Qt.PointingHandCursor)
        self.more_btn.setIconSize(QSize(18, 18))
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        self._themed_icon(self.more_btn.setIcon, "fa6s.ellipsis-vertical", "tool_ic")
        mm = QMenu(self.more_btn)
        # Flud+: resume all, pause all, queue, status, settings, shutdown
        mm.addAction(icon("fa6s.play", "success"), t("start_all"), lambda: self.start_keys(list(self.engine.handles)))
        mm.addAction(icon("fa6s.pause"), t("pause_all"), lambda: self._all(self.engine.pause))
        mm.addAction(icon("fa6s.stop", "danger"), t("stop_all"), lambda: self._all(self.engine.stop))
        mm.addSeparator()
        mm.addAction(icon("fa6s.square-check", "primary"), t("material_select_all"), lambda: self._select_all(True))
        mm.addAction(icon("fa6s.square", "secondary"), t("material_clear"), lambda: self._select_all(False))
        mm.addSeparator()
        qm = mm.addMenu(icon("fa6s.arrow-down-1-9"), t("queue_menu"))
        for lbl, where in (("queue_top", "top"), ("queue_up", "up"), ("queue_down", "down"), ("queue_bottom", "bottom")):
            qm.addAction(t(lbl), lambda _=False, w=where: self.queue_move(w))
        mm.addAction(icon("fa6s.chart-simple"), t("tab_stats"), self.stats_window)
        mm.addAction(icon("fa6s.gear"), t("settings"), lambda: self.settings_dialog())
        pw = mm.addMenu(icon("fa6s.power-off"), t("pw_menu"))
        pw_acts = []
        for kind in ("none", "sleep", "hibernate", "shutdown"):
            act = pw.addAction(t("pw_" + kind))
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, k=kind: self.set_after_done(k))
            pw_acts.append((kind, act))
        pw.aboutToShow.connect(lambda: [a.setChecked(self.after_done == k) for k, a in pw_acts])
        mm.addSeparator()
        mm.addAction(icon("fa6s.magnet", "ic_magnet"), t("add_magnet"), self.add_magnet_dialog)
        mm.addAction(icon("fa6s.file-circle-plus", "ic_create"), t("create_torrent"), self.create_torrent_dialog)
        mm.addAction(icon("fa6s.file-pen", "info"), t("te_title"), self.torrent_editor)
        mm.addAction(icon("fa6s.folder-tree", "info"), t("ft_title"), lambda: self.folder_trackers())
        mm.addAction(icon("fa6s.rss", "orange"), t("rss_title"), self.rss_dialog)
        mm.addAction(icon("fa6s.file-circle-question"), t("fs_title"), self.file_search)
        mm.addAction(icon("fa6s.broom", "orange"), t("lo_title"), self.leftovers_dialog)
        mm.addAction(icon("fa6s.file-excel"), t("xl_menu"), self.export_list)
        self.more_btn.setMenu(mm)
        self.more_btn.hide()
        lay.addWidget(self.more_btn)
        self._build_clean_tools(lay)
        self.b_new, self.b_add = b_new, b_add
        self._tb_icons = (b_url, b_del, self.q_up, self.q_down)      # never with a text in the Clean look
        self._actions_lay = lay
        return lay

    def _fit_toolbar(self) -> None:
        """Texts on the buttons as long as the whole row fits the window, icons only where it does not."""
        lay = getattr(self, "_actions_lay", None)
        page = getattr(self, "main_box", None)
        if lay is None or page is None or theme.current_style == "material":
            return
        m, a = page.layout().contentsMargins(), lay.contentsMargins()
        room = page.width() - m.left() - m.right() - a.left() - a.right()
        words = theme.current_style != "clean"

        self.search.setFixedWidth(230 if words or page.width() >= 1000 else 180)

        def need() -> int:
            total = 0
            for i in range(lay.count()):
                w = lay.itemAt(i).widget()
                if w is not None and w.isHidden():
                    continue
                if w is None:                      # the stretch: nothing but its spacing
                    width = 0
                elif w is self.search:
                    width = w.minimumWidth()
                elif isinstance(w, QToolButton):   # its size comes from the style sheet
                    width = max(w.sizeHint().width(), w.minimumSizeHint().width(), 32)
                else:
                    width = w.sizeHint().width()
                total += width + lay.spacing()
            return total

        def show(b, text):
            b.setText(text)
            b.setProperty("bare", not text)
            b.style().unpolish(b)
            b.style().polish(b)
        for b, text in self._tb_text.items():
            b.setMinimumWidth(0)
            show(b, text if words else "" if b in self._tb_icons else t("cl_add") if b is self.b_add else text)
        for group in self._tb_groups:
            if need() <= room:
                break
            for b in group:
                show(b, "")

    def set_details(self, on: bool) -> None:
        """F4: the panel with Summary, Files, Trackers… Hidden — the list gets the whole height."""
        self.cfg["details_panel"] = on
        self.details_box.setVisible(on)
        self.det_btn.setChecked(on)
        if on:
            self.refresh_details()

    def _build_kpis(self) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setSpacing(12)
        self.k_down = Kpi("fa6s.arrow-down", "down")
        self.k_up = Kpi("fa6s.arrow-up", "up")
        self.k_active = Kpi("fa6s.bolt", "active")
        self.k_session = Kpi("fa6s.chart-line", "session")
        for k in self.kpis:
            lay.addWidget(k, 1)
        return lay

    @property
    def kpis(self) -> tuple:
        return self.k_down, self.k_up, self.k_active, self.k_session

    def _build_list(self) -> QFrame:
        box = card()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        self.pill_bar = QWidget()
        self.pill_bar.setObjectName("listHead")       # gray header strip in the site style
        self.pill_bar.setAttribute(Qt.WA_StyledBackground, True)
        pills = QHBoxLayout(self.pill_bar)
        pills.setContentsMargins(12, 9, 12, 9)
        pills.setSpacing(6)
        self.sel_all_btn = QToolButton()               # Material: select every torrent shown / clear
        self.sel_all_btn.setObjectName("iconBtn")
        self.sel_all_btn.setCursor(Qt.PointingHandCursor)
        self.sel_all_btn.setIconSize(QSize(18, 18))
        self.sel_all_btn.setToolTip(t("material_select_all"))
        self.sel_all_btn.clicked.connect(lambda: self._select_all_toggle())
        self._themed_icon(self.sel_all_btn.setIcon, "fa6s.square-check", "primary")
        self.sel_all_btn.hide()
        pills.addWidget(self.sel_all_btn)
        self.pill_group = QButtonGroup(self)
        self.pills: dict[str, QPushButton] = {}
        pill_icons = {"all": ("fa6s.layer-group", "primary"), "downloading": ("fa6s.arrow-down", "primary"),
                      "seeding": ("fa6s.arrow-up", "success"), "paused": ("fa6s.pause", "secondary"),
                      "error": ("fa6s.triangle-exclamation", "danger"),
                      "incomplete": ("fa6s.arrow-down", "primary"), "completed": ("fa6s.check", "success")}
        for key in (*FILTER_STATES, *PROGRESS_FILTERS):
            b = QPushButton(t("f_" + key))
            b.setObjectName("pill")
            # ArtCore Red: the tabs sit on the red bar — white icons there
            self._themed_icon(lambda ic, b=b, n=pill_icons[key][0]: b.setIcon(
                icon(n, "#ffffff") if theme.current_style == "red" else ic), *pill_icons[key])
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.proxy.set_filter(state=k))
            self.pill_group.addButton(b)
            self.pills[key] = b
            pills.addWidget(b)
        self.pills["all"].setChecked(True)
        pills.addStretch()
        # one client, many trackers: filter the list by tracker domain
        self.tracker_combo = QComboBox()
        self.tracker_combo.setMinimumWidth(190)
        self.tracker_combo.addItem(t("tracker_all"), "")
        self.tracker_combo.currentIndexChanged.connect(
            lambda _: self.proxy.set_filter(tracker=self.tracker_combo.currentData() or ""))
        self._themed_icon(lambda ic: self._combo_icons(self.tracker_combo, ic, "fa6s.server"), "fa6s.server")
        self.cat_combo = QComboBox()
        self.cat_combo.setMinimumWidth(170)
        self.cat_combo.currentIndexChanged.connect(
            lambda _: self.proxy.set_filter(category=self.cat_combo.currentData() or ""))
        self._themed_icon(lambda ic: self._combo_icons(self.cat_combo, ic, "fa6s.tag"), "fa6s.tag")
        self.tag_combo = QComboBox()
        self.tag_combo.setMinimumWidth(150)
        self.tag_combo.currentIndexChanged.connect(
            lambda _: self.proxy.set_filter(tag=self.tag_combo.currentData() or ""))
        self._themed_icon(lambda ic: self._combo_icons(self.tag_combo, ic, "fa6s.hashtag"), "fa6s.hashtag")
        self._tags_shown: list[str] | None = None
        pills.addWidget(self.cat_combo)
        pills.addWidget(self.tag_combo)
        pills.addWidget(self.tracker_combo)
        lay.addWidget(self.pill_bar)

        self.model = TorrentModel()
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)
        self.table = GridTableView()
        GridTableView.grid = bool(self.cfg.get("list_grid", False))
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)   # click, Ctrl/Shift+click, drag
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setItemDelegateForColumn(C_PROG, ProgressDelegate(self.table))
        self.table.setItemDelegateForColumn(C_STATE, BadgeDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSortIndicator(C_QUEUE, Qt.AscendingOrder)   # the user's order (Up / Down) until a header is clicked
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
        hh.setSectionsMovable(True)
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self.columns_menu)
        for c, w in ((C_SIZE, 92), (C_PROG, 110), (C_STATE, 128), (C_DOWN, 114), (C_UP, 114),
                     (C_SEEDS, 55), (C_PEERS, 55), (C_RATIO, 65), (C_ETA, 80), (C_TRACKER, 140), (C_CAT, 110)):
            self.table.setColumnWidth(c, w)
        for c in HIDDEN_COLS:
            self.table.setColumnWidth(c, 135)
            hh.setSectionHidden(c, True)
        for c in (C_CAT, C_TAGS):        # both are in the filter sidebar; on again in the header menu
            hh.setSectionHidden(c, True)
        self.table.setColumnWidth(C_QUEUE, 38)
        hh.moveSection(hh.visualIndex(C_QUEUE), 0)          # "#" first, like qBittorrent
        self._default_header = hh.saveState()
        self._fitting = False
        self.table.resized.connect(self._fit_name)
        hh.sectionResized.connect(lambda c, _old, _new: self._fit_name() if c != C_NAME else None)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(lambda _: self.open_folder())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.refresh_details())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._queue_btns())

        # empty state (.st-empty)
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        self.empty_ico = QLabel(); self.empty_ico.setAlignment(Qt.AlignCenter)
        self.empty_ico.setFixedSize(60, 60)
        self._themed_icon(lambda ic: self.empty_ico.setPixmap(ic.pixmap(26, 26)), "fa6s.inbox")
        e1 = QLabel(t("empty_title")); e1.setAlignment(Qt.AlignCenter)
        e1.setStyleSheet("font-weight: 600; font-size: 11pt;")
        e2 = QLabel(t("empty_text")); e2.setObjectName("meta"); e2.setAlignment(Qt.AlignCenter)
        self.empty_title, self.empty_text = e1, e2
        el.addWidget(self.empty_ico, 0, Qt.AlignHCenter)
        el.addWidget(e1)
        el.addWidget(e2)
        el.addStretch()

        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.table)
        self.list_stack.addWidget(empty)

        from .panels import FilterSidebar
        self.sidebar = FilterSidebar()
        self.sidebar.changed.connect(lambda *_: self.proxy.invalidateFilter())
        self.sidebar.action.connect(self._sidebar_action)
        self.hsplit = QSplitter(Qt.Horizontal)
        self.hsplit.setChildrenCollapsible(False)
        self.hsplit.addWidget(self.sidebar)
        self.hsplit.addWidget(self.list_stack)
        self.hsplit.setStretchFactor(1, 1)
        self.hsplit.setSizes([215, 1000])
        lay.addWidget(self.hsplit, 1)
        lay.addWidget(self._build_red_now())

        # "drop here" hint over the list while something addable is dragged onto the window
        self.drop_hint = QLabel(box)
        self.drop_hint.setAlignment(Qt.AlignCenter)
        self.drop_hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.drop_hint.hide()
        self._list_box = box
        self._build_material_bar(box)
        return box

    @staticmethod
    def _combo_icons(cb: QComboBox, ic: QIcon, name: str) -> None:
        """ArtCore Red: the closed box sits on the red bar — its first entry ("All …") gets a light icon
        (rose in the light theme: it also has to be seen on the white drop-down list)."""
        light = "#ffffff" if theme.current_name == "dark" else "#F7B9C0"
        for i in range(cb.count()):
            cb.setItemIcon(i, icon(name, light) if i == 0 and theme.current_style == "red" else ic)

    NAME_MIN = 280

    def _fit_name(self) -> None:
        """The name column takes all the free width; when the other columns leave less than NAME_MIN it
        keeps that much and the list scrolls sideways instead of cutting every name to a few letters."""
        if self._fitting or self._card_on:
            return
        hh = self.table.horizontalHeader()
        others = sum(hh.sectionSize(c) for c in range(len(COLS)) if c != C_NAME and not hh.isSectionHidden(c))
        room = self.table.viewport().width() - others
        self._fitting = True
        try:
            if room >= self.NAME_MIN:
                hh.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
            else:
                wide = hh.sectionSize(C_NAME) if hh.sectionResizeMode(C_NAME) == QHeaderView.Interactive else 0
                hh.setSectionResizeMode(C_NAME, QHeaderView.Interactive)      # may be dragged wider by hand
                hh.resizeSection(C_NAME, max(self.NAME_MIN, wide))
        finally:
            self._fitting = False

    _PAUSED = ("paused", "stopped", "queued", "missing")

    def _selected_rows(self) -> list:
        keys = set(self.selected_keys())
        return [r for r in self.model.rows if r.key in keys]

    def _toggle_pause_selected(self) -> None:
        """One button like in Flud+: pauses what runs, starts what is stopped."""
        rows = self._selected_rows()
        if rows and all(r.state in self._PAUSED for r in rows):
            self.start_selected(all_if_none=False)
        else:
            self._each(self.engine.pause, all_if_none=False)

    def _reannounce_selected(self) -> None:
        keys = self.selected_keys()
        for k in keys:
            self.engine.reannounce(k)
        if keys:
            self.toast("info", t("reannounce"), "")
            if theme.current_style == "material":       # show what the trackers answer, announce by announce
                self.tabs.setCurrentWidget(self.tr_tbl)
                self._set_tracker_detail(True)
                QTimer.singleShot(1200, self.refresh_details)     # the first answers arrive almost at once
                QTimer.singleShot(4000, self.refresh_details)

    _tr_detail = False

    def _set_tracker_detail(self, on: bool) -> None:
        """Material: trackers as the full table (URL, tier, protocol, state, peers, seeds … per announce)
        instead of the two-line cards."""
        self._tr_detail = on
        chip = getattr(self, "tr_detail_chip", None)
        if chip is not None and chip.isChecked() != on:
            chip.blockSignals(True); chip.setChecked(on); chip.blockSignals(False)
        self._apply_tracker_detail()

    def _apply_tracker_detail(self) -> None:
        tree = self.tr_tbl
        detail = theme.current_style == "material" and self._tr_detail
        if detail == getattr(self, "_tr_detail_on", False) or "tr" not in self._hdr_saved:
            if not detail:
                self._tr_detail_on = False
            return
        self._tr_detail_on = detail
        h = tree.header()
        if detail:
            tree.setItemDelegateForColumn(0, QStyledItemDelegate(tree))
            h.setMinimumHeight(0); h.setMaximumHeight(16777215)
            h.restoreState(self._hdr_saved["tr"])
            for c in range(tree.columnCount()):
                tree.setColumnHidden(c, False)
            h.setFixedHeight(36)
            tree.setUniformRowHeights(False)
            tree.expandAll()
        else:
            for c in range(1, tree.columnCount()):
                tree.setColumnHidden(c, True)
            h.setFixedHeight(1)
            tree.setItemDelegateForColumn(0, MaterialTreeDelegate(tree, "trackers", None))
            h.setSectionResizeMode(0, QHeaderView.Stretch)
            tree.setUniformRowHeights(True)
        tree.viewport().update()

    def _update_pause_btn(self) -> None:
        b = getattr(self, "_mat_btns", {}).get("pause")
        if b is None:
            return
        rows = self._selected_rows()
        play = bool(rows) and all(r.state in self._PAUSED for r in rows)
        b.setIcon(icon("fa6s.play" if play else "fa6s.pause", "secondary"))
        b.setToolTip(t("start") if play else t("pause"))
        for k, w in self._mat_btns.items():          # nothing selected: the bar's buttons wait
            w.setEnabled(bool(rows))

    def _sync_empty(self, have_rows: bool) -> None:
        """Empty page: no torrents at all, or none in the chosen status tab (\"No completed torrents\")."""
        if not have_rows:
            self.empty_title.setText(t("empty_title")); self.empty_text.setText(t("empty_text"))
            self.list_stack.setCurrentIndex(1)
            return
        if self.proxy.rowCount() == 0:
            # Search/category/tag/tracker filters can also produce an empty result.
            # Keep the status-specific message only when no extra filter is active.
            extra_filter = bool(self.proxy.text or self.proxy.sidebar or self.proxy.tracker
                                or self.proxy.category or self.proxy.tag)
            st = self.proxy.state
            key = ("empty_filtered" if extra_filter else
                   {"completed": "material_no_completed",
                    "incomplete": "material_no_incomplete"}.get(st, "empty_filtered"))
            self.empty_title.setText(t(key)); self.empty_text.setText("")
            self.list_stack.setCurrentIndex(1)
            return
        self.list_stack.setCurrentIndex(0)

    def _build_material_bar(self, box) -> None:
        """Material floating action bar (pause, recheck, magnet, properties, delete) over the list's
        bottom-right corner; only visible in the Material look."""
        from PySide6.QtCore import QObject
        from PySide6.QtWidgets import QGraphicsDropShadowEffect, QToolButton
        bar = QFrame(box)
        bar.setObjectName("materialBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 4, 8, 4); bl.setSpacing(2)
        # Flud+ order: pause, recheck, announce, share, save .torrent, delete, properties
        self._mat_btns = {}
        for key, icon_name, tip, fn in (
                ("pause", "fa6s.pause", t("pause"), self._toggle_pause_selected),
                ("recheck", "fa6s.arrows-rotate", t("recheck"), self.recheck_selected),
                ("announce", "fa6s.bullhorn", t("reannounce"), self._reannounce_selected),
                ("share", "fa6s.share-nodes", t("material_share"), self.copy_magnet),
                ("save", "fa6s.floppy-disk", t("material_save_torrent"), self.export_selected),
                ("remove", "fa6s.trash-can", t("remove"), self.remove_selected),
                ("props", "fa6s.sliders", t("properties").rstrip("…"), self.properties_dialog)):
            b = QToolButton(); b.setObjectName("materialBtn"); b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor); b.setIconSize(QSize(18, 18))
            b.clicked.connect(lambda _=False, f=fn: f())
            self._themed_icon(b.setIcon, icon_name)
            self._mat_btns[key] = b
            bl.addWidget(b)
        sh = QGraphicsDropShadowEffect(bar)
        sh.setBlurRadius(18); sh.setOffset(0, 3); sh.setColor(QColor(0, 0, 0, 70))
        bar.setGraphicsEffect(sh)
        bar.hide()
        self.material_bar = bar
        fab = QPushButton("+   " + t("add_torrent"), box)
        fab.setObjectName("materialFab")
        fab.setCursor(Qt.PointingHandCursor)
        fab.clicked.connect(self.add_torrent_dialog)
        fsh = QGraphicsDropShadowEffect(fab)
        fsh.setBlurRadius(18); fsh.setOffset(0, 3); fsh.setColor(QColor(0, 0, 0, 80))
        fab.setGraphicsEffect(fsh)
        fab.hide()
        self.material_fab = fab
        ed = QToolButton(box)                      # round gray pencil: edit the selected torrent
        ed.setObjectName("materialEdit")
        ed.setCursor(Qt.PointingHandCursor)
        ed.setIconSize(QSize(18, 18))
        ed.setToolTip(t("material_edit"))
        ed.clicked.connect(lambda: self.properties_dialog())
        self._themed_icon(ed.setIcon, "fa6s.pencil", "#ffffff")
        ed.hide()
        self.material_edit = ed

        win_ = self

        class _Place(QObject):
            def eventFilter(self_, o, e):
                if e.type() == QEvent.Resize and bar.isVisible():
                    win_._place_material_overlays()
                return False
        self._material_place = _Place(box)
        box.installEventFilter(self._material_place)

    # ── Material strips over the Files / Trackers lists ───────────
    _VIDEO_EXT = {".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m4v", ".ts", ".webm", ".mpg", ".mpeg", ".flv"}

    def _attach_strip(self, tree, strip, height: int, bottom: bool = False) -> None:
        from PySide6.QtCore import QObject

        def place(o):
            strip.setGeometry(0, (o.height() - height) if bottom else 0, o.width(), height)

        class _Resize(QObject):
            def eventFilter(self_, o, e):
                if e.type() == QEvent.Resize:
                    place(o)
                return False
        flt = _Resize(tree)
        tree.installEventFilter(flt)
        strip._flt = flt
        strip._h = height
        strip._place = place
        strip._bottom = bottom

    def _material_strips(self, want: bool) -> None:
        if not hasattr(self, "files_strip"):
            fs = QWidget(self.files_tbl); fs.setObjectName("materialStrip")
            fl = QHBoxLayout(fs); fl.setContentsMargins(12, 8, 12, 8); fl.setSpacing(8)
            self._chips = {}
            for key, label in (("done", "material_done"), ("inc", "material_incomplete"), ("vid", "material_video")):
                b = QPushButton(t(label)); b.setObjectName("materialChip"); b.setCheckable(True)
                b.setCursor(Qt.PointingHandCursor)
                b.toggled.connect(lambda _=False: self._files_apply_chips())
                fl.addWidget(b); self._chips[key] = b
            fl.addStretch()
            for label, prio in (("material_select_all", PRIO_NORMAL), ("material_deselect", PRIO_SKIP)):
                b = QPushButton(t(label)); b.setObjectName("materialLink"); b.setCursor(Qt.PointingHandCursor)
                b.clicked.connect(lambda _=False, p=prio: self._files_all(p))
                fl.addWidget(b)
            self._attach_strip(self.files_tbl, fs, 48)
            self.files_strip = fs
            ts = QWidget(self.tr_tbl); ts.setObjectName("materialFloat")     # Flud+: small, centred, under the list
            tl = QHBoxLayout(ts); tl.setContentsMargins(0, 6, 0, 8)
            ab = QPushButton("+  " + t("material_add_tracker")); ab.setObjectName("materialTonalSmall")
            ab.setCursor(Qt.PointingHandCursor)
            ab.clicked.connect(lambda: self.edit_trackers())
            self.tr_detail_chip = QPushButton(t("material_tr_detail")); self.tr_detail_chip.setObjectName("materialChip")
            self.tr_detail_chip.setCheckable(True); self.tr_detail_chip.setCursor(Qt.PointingHandCursor)
            self.tr_detail_chip.toggled.connect(self._set_tracker_detail)
            tl.addStretch(); tl.addWidget(ab); tl.addSpacing(10); tl.addWidget(self.tr_detail_chip); tl.addStretch()
            self._attach_strip(self.tr_tbl, ts, 52, bottom=True)
            self.tr_strip = ts
        for tree, strip in ((self.files_tbl, self.files_strip), (self.tr_tbl, self.tr_strip)):
            strip._place(tree)
            strip.setVisible(want)
            if getattr(strip, "_bottom", False) and hasattr(tree, "set_footer"):
                tree.set_footer(strip._h if want else 0)
        if not want:
            for b in self._chips.values():
                b.blockSignals(True); b.setChecked(False); b.blockSignals(False)
        self._files_apply_chips()

    def _files_apply_chips(self) -> None:
        if not hasattr(self, "_chips"):
            return
        on = {k: b.isChecked() for k, b in self._chips.items()}
        tree = self.files_tbl
        for leaf in tree.leaves.values():
            pr = leaf.data(2, Qt.UserRole) or 0
            ext = os.path.splitext(leaf.text(0))[1].lower()
            ok = ((not on["done"] or pr >= 0.999) and (not on["inc"] or pr < 0.999)
                  and (not on["vid"] or ext in self._VIDEO_EXT))
            leaf.setHidden(not ok)
        for f in reversed(tree.folders):
            f.setHidden(f.childCount() > 0 and all(f.child(i).isHidden() for i in range(f.childCount())))

    def _files_all(self, prio: int) -> None:
        key = self.files_tbl.key
        if key and self.files_tbl.leaves:
            self.engine.set_file_priority(key, list(self.files_tbl.leaves.keys()), prio)
            self.refresh_files(key)

    def _files_check(self, idxs: list, wanted: bool) -> None:
        key = self.files_tbl.key
        if key:
            self.engine.set_file_priority(key, idxs, PRIO_NORMAL if wanted else PRIO_SKIP)
            self.refresh_files(key)

    # ── Material: several torrents selected → action bar over the header ──
    def _build_sel_bar(self, head) -> None:
        from PySide6.QtCore import QObject
        bar = QFrame(head)
        bar.setObjectName("selBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 0, 14, 0)
        bl.setSpacing(6)

        def tool(icon_name, tip, fn):
            b = QToolButton(); b.setObjectName("iconBtn"); b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor); b.setIconSize(QSize(20, 20))
            b.clicked.connect(lambda _=False: fn())
            self._themed_icon(b.setIcon, icon_name, "primary_text")
            return b
        bl.addWidget(tool("fa6s.xmark", t("material_clear"), lambda: self.table.clearSelection()))
        self.sel_label = QLabel(); self.sel_label.setObjectName("selLabel")
        bl.addWidget(self.sel_label)
        bl.addStretch()
        bl.addWidget(tool("fa6s.check-double", t("material_select_all"), lambda: self._select_all(True)))
        bl.addWidget(tool("fa6s.play", t("start"), lambda: self.start_selected(all_if_none=False)))
        bl.addWidget(tool("fa6s.pause", t("pause"), lambda: self._each(self.engine.pause, all_if_none=False)))
        bl.addWidget(tool("fa6s.stop", t("stop"), lambda: self._each(self.engine.stop, all_if_none=False)))
        bl.addWidget(tool("fa6s.trash-can", t("remove"), lambda: self.remove_selected()))
        bar.hide()
        self.sel_bar = bar

        class _Cover(QObject):
            def eventFilter(self_, o, e):
                if e.type() == QEvent.Resize:
                    bar.setGeometry(0, 0, o.width(), o.height())
                return False
        self._sel_cover = _Cover(head)
        head.installEventFilter(self._sel_cover)

    _sel_forced = False

    def _select_all(self, on: bool) -> None:
        """Select (or clear) every torrent that is shown now - the list filters decide which ones."""
        self._sel_forced = on
        self.table.setFocus()
        self.table.selectAll() if on else self.table.clearSelection()
        self._update_sel_bar()

    def _select_all_toggle(self) -> None:
        total = self.table.model().rowCount()
        self._select_all(bool(total) and len(self.selected_keys()) < total)

    def _update_sel_bar(self, *_args) -> None:
        self._update_pause_btn()
        n = len(self.selected_keys()) if theme.current_style == "material" else 0
        if n == 0:
            self._sel_forced = False
        show = n >= 2 or (self._sel_forced and n >= 1)      # "select all" also works with a single torrent
        if show:
            total = self.table.model().rowCount()
            self.sel_label.setText(f"{t('material_selected')} {n} / {total}")
            self.sel_bar.setGeometry(0, 0, self.sel_bar.parent().width(), self.sel_bar.parent().height())
            self.sel_bar.raise_()
        self.sel_bar.setVisible(show)

    # ── Material: sort menu ─────────────────────────────────────
    SORT_OPTS = (("col_queue", C_QUEUE), ("col_name", C_NAME), ("col_size", C_SIZE), ("col_progress", C_PROG),
                 ("col_down", C_DOWN), ("col_up", C_UP), ("col_ratio", C_RATIO), ("col_eta", C_ETA),
                 ("col_seeds", C_SEEDS))

    def _build_sort_menu(self) -> None:
        mm = QMenu(self.sort_btn)
        self._sort_cols = QActionGroup(mm)
        self._sort_cols.setExclusive(True)
        self._sort_col_acts = {}
        for key, col in self.SORT_OPTS:
            a = mm.addAction(t(key))
            a.setCheckable(True)
            self._sort_cols.addAction(a)
            self._sort_col_acts[col] = a
            a.triggered.connect(lambda _=False, c=col: self._apply_sort(col=c))
        mm.addSeparator()
        self._sort_dir = QActionGroup(mm)
        self._sort_dir.setExclusive(True)
        self._sort_dir_acts = {}
        for desc, label in ((False, "material_asc"), (True, "material_desc")):
            a = mm.addAction(t(label))
            a.setCheckable(True)
            self._sort_dir.addAction(a)
            self._sort_dir_acts[desc] = a
            a.triggered.connect(lambda _=False, d=desc: self._apply_sort(desc=d))
        mm.addSeparator()
        self._red_groups_act = mm.addAction(t("red_groups"))
        self._red_groups_act.setCheckable(True)
        self._red_groups_act.triggered.connect(lambda on: self.set_red_groups(on))
        mm.aboutToShow.connect(self._sync_sort_menu)
        mm.aboutToShow.connect(lambda: (self._red_groups_act.setVisible(theme.current_style == "red"),
                                        self._red_groups_act.setChecked(bool(self.cfg.get("red_groups", True)))))
        self.sort_btn.setMenu(mm)

    def _sort_state(self):
        hh = self.table.horizontalHeader()
        return hh.sortIndicatorSection(), hh.sortIndicatorOrder() == Qt.DescendingOrder

    def _sync_sort_menu(self) -> None:
        col, desc = self._sort_state()
        if col in self._sort_col_acts:
            self._sort_col_acts[col].setChecked(True)
        self._sort_dir_acts[desc].setChecked(True)

    def _apply_sort(self, col=None, desc=None) -> None:
        cur_col, cur_desc = self._sort_state()
        col = cur_col if col is None else col
        desc = cur_desc if desc is None else desc
        self.table.sortByColumn(col, Qt.DescendingOrder if desc else Qt.AscendingOrder)

    # ── Material card list ────────────────────────────────────────
    _card_on = False
    _card_saved: "QByteArray | None" = None
    _split_restored = None         # orientation of the splitter state read at start-up

    def _toggle_card(self, r) -> None:
        if MaterialCardDelegate._running(r):
            self.engine.pause(r.key)
        else:
            self.start_keys([r.key])
        self.tick()

    def _sync_card_mode(self) -> None:
        """The Material look shows every torrent as a card (all columns folded into the name column);
        other looks get their own columns back. The user's column layout is kept aside."""
        want = theme.current_style == "material"
        red = theme.current_style == "red"
        clean_ = theme.current_style == "clean"
        cards = want or red
        if not clean_:
            self._leave_clean()
        hh = self.table.horizontalHeader()
        if cards and not self._card_on:
            self._card_saved = hh.saveState()
            for c in range(len(COLS)):
                hh.setSectionHidden(c, c != C_NAME)
            hh.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
            hh.hide()
            self._card_on = True
        if cards:
            if red:
                self.table.setItemDelegateForColumn(C_NAME, RedCardDelegate(self.table, lambda: self._red_groups))
                self.table.verticalHeader().setDefaultSectionSize(RedCardDelegate.H)
            else:
                self.table.setItemDelegateForColumn(C_NAME, MaterialCardDelegate(self.table, self._toggle_card))
                self.table.verticalHeader().setDefaultSectionSize(MaterialCardDelegate.H)
        if not cards and self._card_on:
            self.table.setItemDelegateForColumn(C_NAME, QStyledItemDelegate(self.table))
            if self._card_saved is not None:
                hh.restoreState(self._card_saved)
            hh.show()
            self._card_on = False
            self.table.verticalHeader().setDefaultSectionSize(self._row_height())
            self._card_saved = None
            self._fit_name()
        pt = self.peers_tbl
        if want:
            for c in range(1, pt.columnCount()):
                pt.setColumnHidden(c, True)
            pt.horizontalHeader().hide()
            pt.setItemDelegateForColumn(0, PeerCardDelegate(pt))
            pt.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
            pt.verticalHeader().setDefaultSectionSize(PeerCardDelegate.H)
        else:
            for c in range(pt.columnCount()):
                pt.setColumnHidden(c, False)
            pt.horizontalHeader().show()
            pt.setItemDelegateForColumn(0, QStyledItemDelegate(pt))
            pt.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
            pt.verticalHeader().setDefaultSectionSize(30)
        self.peers_add_btn.setVisible(want)
        self.material_bar.setVisible(want)
        self.material_fab.setVisible(want)
        self.material_edit.setVisible(want)
        self._place_material_overlays()
        # header: hamburger + title only; filters = status tabs, the sidebar is a drawer
        for cb in (self.tracker_combo, self.cat_combo, self.tag_combo):       # Material: narrower, so tabs fit
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon if want
                                   else QComboBox.AdjustToContentsOnFirstShow)
            cb.setMinimumContentsLength(9 if want else 0)
            cb.setMaximumWidth(128 if want else 16777215)
        for k, b in self.pills.items():          # Material: three status tabs, the others: five
            b.setVisible(k in MATERIAL_TABS if want else k not in PROGRESS_FILTERS)
        if self.proxy.state not in (MATERIAL_TABS if want else FILTER_STATES):
            self.proxy.set_filter(state="all")
            self.pills["all"].setChecked(True)
        # Flud+ on a wide window: list on the left, details beside it (otherwise list above details)
        if getattr(self, "_split_mat", None) is None and not clean_ \
                and self._split_restored == (Qt.Horizontal if want else Qt.Vertical):
            self._split_mat = want                       # the sizes of the last run are already there
            self._split_restored = None
        if not clean_ and getattr(self, "split", None) is not None and getattr(self, "_split_mat", None) != want:
            self.split.setOrientation(Qt.Horizontal if want else Qt.Vertical)
            self.split.setSizes([780, 520] if want else [470, 210])
            self._split_mat = want
        self.menu_btn.setVisible(want)
        self.head_icon.setVisible(not want)
        self.meta.setVisible(not want)
        on_now = getattr(self, "_material_ui_on", False)
        if want and not on_now:
            self.cfg.setdefault("sidebar_pre_material", bool(self.cfg.get("sidebar")))
            self.set_sidebar(False)
        elif not want and on_now:
            self.set_sidebar(bool(self.cfg.pop("sidebar_pre_material", True)))
        self._material_ui_on = want
        # top rows: Material keeps only search & icons, everything else is in the FAB, bar and ⋮ menu
        for i in range(self._actions_lay.count()):
            w = self._actions_lay.itemAt(i).widget()
            if isinstance(w, (QPushButton, QFrame)) and w not in (self.update_pill, self.power_pill):
                w.setVisible(not want)
        self.more_btn.setVisible(want)
        self.sort_btn.setVisible(want)
        self.link_btn.setVisible(want)
        self.sel_all_btn.setVisible(want)
        self.rss_btn.setVisible(want)
        for w in (self.sb_btn, self.compact_btn, self.fs_btn, self.xl_btn):    # Flud+: search, link, sort, ⋮
            w.setVisible(not want)
        for k in (self.k_down, self.k_up, self.k_active, self.k_session):
            k.setVisible(not want)
        self.det_btn.setVisible(not want)
        if want:                              # the details are half of that look and it has no button for them
            self.set_details(True)
        tb = self.tabs.tabBar()
        tb.setExpanding(want)
        tb.setDrawBase(False)                 # a light line over the tabs in the dark looks
        # files & trackers: two-line rows
        for name, tree, mode in (("files", self.files_tbl, "files"), ("tr", self.tr_tbl, "trackers")):
            if want and name not in self._hdr_saved:
                self._hdr_saved[name] = tree.header().saveState()
                for c in range(1, tree.columnCount()):
                    tree.setColumnHidden(c, True)
                if mode == "files":
                    tree.header().setFixedHeight(48)           # room for the chips strip
                else:
                    tree.header().setFixedHeight(1)
                tree.setItemDelegateForColumn(0, MaterialTreeDelegate(
                    tree, mode, self._files_check if mode == "files" else None))
                tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
                tree.setUniformRowHeights(True)
            elif not want and not clean_ and name in self._hdr_saved:
                tree.setItemDelegateForColumn(0, QStyledItemDelegate(tree))
                tree.header().restoreState(self._hdr_saved.pop(name))
                for c in range(tree.columnCount()):
                    tree.setColumnHidden(c, False)
                tree.header().setMinimumHeight(0)
                tree.header().setMaximumHeight(16777215)
                tree.header().resizeSection(0, tree.header().sectionSize(0))
            tree.viewport().update()
        if not getattr(self, "_sel_connected", False):
            self.table.selectionModel().selectionChanged.connect(self._update_sel_bar)
            self._sel_connected = True
        self._update_sel_bar()
        self._material_strips(want)
        if not want:
            self._tr_detail_on = False
        else:
            self._apply_tracker_detail()
        if getattr(self, "_sum_style", None) != theme.current_style:
            self._rebuild_summary()
        self._sync_red_mode(red)
        if clean_:
            self._enter_clean()
        self.table.viewport().update()

    # ── ArtCore Red (like ArtCore Music Mobile) ───────────────────
    _red_groups: dict | None = None
    _red_on = False

    def _build_red_now(self) -> QFrame:
        """The bottom red bar: the selected torrent like «now playing» — tile, name, numbers, folder and
        tracker; open folder, stop, a big round start / pause, remove."""
        bar = QFrame(); bar.setObjectName("redNow")
        h = QHBoxLayout(bar); h.setContentsMargins(18, 10, 18, 10); h.setSpacing(14)
        self.red_tile = QLabel(); self.red_tile.setFixedSize(54, 54); self.red_tile.setAlignment(Qt.AlignCenter)
        self.red_tile.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #8E1022, stop:1 #1A0A0E);"
                                    " border-radius: 9px;")
        h.addWidget(self.red_tile)
        col = QVBoxLayout(); col.setSpacing(1)
        self.red_name = QLabel(); self.red_name.setStyleSheet("font-size: 11.5pt; font-weight: 700;")
        self.red_sub = QLabel(); self.red_sub.setObjectName("redNowSub")
        self.red_path = QLabel(); self.red_path.setObjectName("redNowPath")
        for w in (self.red_name, self.red_sub, self.red_path):
            w.setMinimumWidth(10)
            col.addWidget(w)
        h.addLayout(col, 1)

        def tb(icon_name, tip, slot):
            b = QToolButton(); b.setToolTip(tip); b.setCursor(Qt.PointingHandCursor)
            b.setIcon(qta.icon(icon_name, color="#ffffff")); b.setIconSize(QSize(20, 20))
            b.clicked.connect(slot)
            h.addWidget(b)
            return b
        tb("fa6s.folder-open", t("open_folder"), self.open_folder)
        tb("fa6s.stop", t("stop"), lambda: (self._each(self.engine.stop), self.tick()))
        self.red_big = QPushButton(); self.red_big.setObjectName("redBig"); self.red_big.setFixedSize(60, 60)
        self.red_big.setIconSize(QSize(24, 24)); self.red_big.setCursor(Qt.PointingHandCursor)
        self.red_big.clicked.connect(self._red_toggle)
        h.addWidget(self.red_big)
        tb("fa6s.trash-can", t("remove"), self.remove_selected)
        bar.hide()
        self.red_now = bar
        self._red_key = ""
        return bar

    def _red_row(self):
        keys = self.selected_keys()
        rows = {r.key: r for r in self.model.rows}
        if keys and keys[0] in rows:
            return rows[keys[0]]
        act = [r for r in self.model.rows if r.down_rate > 0] or [r for r in self.model.rows if r.up_rate > 0]
        return max(act, key=lambda r: r.down_rate + r.up_rate) if act else None

    def _red_toggle(self):
        r = self._red_row()
        if r is None:
            return
        if MaterialCardDelegate._running(r):
            self.engine.pause(r.key)
        else:
            self.start_keys([r.key])
        self.tick()

    def _red_now_update(self) -> None:
        if not self._red_on:
            return
        r = self._red_row()
        self.red_now.setEnabled(r is not None)
        if r is None:
            self.red_name.setText(t("red_none"))
            self.red_sub.setText(""); self.red_path.setText("")
            self.red_big.setIcon(qta.icon("fa6s.play", color=theme.RED_MAIN))
            self.red_tile.clear()
            return
        fm = QFontMetrics(self.red_name.font())
        self.red_name.setText(fm.elidedText(r.name, Qt.ElideMiddle, max(100, self.red_name.width())))
        bits = [t("red_done_of", fmt_size(r.done or int(r.size * r.progress)), fmt_size(r.size)) if r.progress < 1
                else fmt_size(r.size)]
        if r.progress < 1 and r.eta >= 0:
            bits.append(t("red_left", fmt_eta(r.eta)))
        bits.append(t("red_seeds", r.seeds, r.peers))
        if r.down_rate > 0:
            bits.append("↓ " + fmt_speed(r.down_rate))
        if r.up_rate > 0:
            bits.append("↑ " + fmt_speed(r.up_rate))
        bits.append(t("red_ratio", f"{r.ratio:.2f}"))
        self.red_sub.setText(" · ".join(bits))
        self.red_path.setText(f"{r.save_path} · {r.tracker_host}")
        if self._red_key != (r.key, r.kind):
            self._red_key = (r.key, r.kind)
            self.red_tile.setPixmap(qta.icon(RED_KIND_ICON.get(r.kind, "fa6s.file"), color="#ffffff").pixmap(26, 26))
        self.red_big.setIcon(qta.icon("fa6s.pause" if MaterialCardDelegate._running(r) else "fa6s.play",
                                      color=theme.RED_MAIN))

    def _red_regroup(self) -> None:
        """Group headings (first row of every tracker) while the list is sorted by tracker."""
        if not self._red_on:
            return
        groups = None
        col, _desc = self._sort_state()
        if self.cfg.get("red_groups", True) and col == C_TRACKER:
            rows = [_row_of(self.proxy.index(i, C_NAME)) for i in range(self.proxy.rowCount())]
            groups = {}
            start = 0
            for i in range(len(rows) + 1):
                if i == len(rows) or (i > start and rows[i].tracker_host != rows[start].tracker_host):
                    part = rows[start:i]
                    if part:
                        up = sum(getattr(x, "uploaded", 0) for x in part)
                        base = sum(max(getattr(x, "downloaded", 0), int(x.size * x.progress)) for x in part)
                        groups[start] = (part[0].tracker_host, len(part), up / base if base else 0.0,
                                         sum(x.size for x in part))
                    start = i
        if groups != self._red_groups:
            self._red_groups = groups
            self.table.resizeRowsToContents()

    def set_red_groups(self, on: bool) -> None:
        self.cfg["red_groups"] = on
        if on:
            self._apply_sort(col=C_TRACKER, desc=False)
        self._red_regroup()
        self.table.viewport().update()

    def _sync_red_mode(self, red: bool) -> None:
        """Turn the ArtCore Red layout on / off (the colours come from theme.red_qss): tabs on the red list
        head instead of the sidebar (☰ brings it back), no KPI tiles (the numbers are in the bottom bar and the
        status bar), list grouped by tracker, the «now playing» bar. The toolbar buttons stay."""
        changed = red != self._red_on
        self._red_on = red
        if not changed:
            pass
        elif red:
            self.cfg.setdefault("sidebar_pre_red", bool(self.cfg.get("sidebar")))
            self.set_sidebar(False)
            self._red_prev_sort = self._sort_state()
            if self.cfg.get("red_groups", True):
                self._apply_sort(col=C_TRACKER, desc=False)
            if not getattr(self, "_red_hooked", False):
                self.proxy.layoutChanged.connect(lambda *_: self._red_regroup())
                self.proxy.rowsInserted.connect(lambda *_: self._red_regroup())
                self.proxy.rowsRemoved.connect(lambda *_: self._red_regroup())
                self.proxy.modelReset.connect(lambda *_: self._red_regroup())
                self.table.selectionModel().selectionChanged.connect(lambda *_: self._red_now_update())
                self._red_hooked = True
        else:                                          # leaving the red look
            pre = bool(self.cfg.pop("sidebar_pre_red", True))
            if theme.current_style == "material":     # Material keeps its own drawer; hand the choice over
                self.cfg["sidebar_pre_material"] = pre
            else:
                self.set_sidebar(pre)
            prev = getattr(self, "_red_prev_sort", None)
            if prev is not None:
                self._apply_sort(col=prev[0], desc=prev[1])
            self._red_groups = None
            vh = self.table.verticalHeader()
            for i in range(self.proxy.rowCount()):
                vh.resizeSection(i, vh.defaultSectionSize())
        self.red_now.setVisible(red)
        self.menu_btn.setVisible(red or theme.current_style == "material")
        self.sort_btn.setVisible(red or theme.current_style == "material")
        for k in (self.k_down, self.k_up, self.k_active, self.k_session):
            k.setVisible(not red and theme.current_style != "material" and self.cfg.get("kpi_mode", "line") != "off")
        self._red_regroup()
        self._red_now_update()

    def _place_material_overlays(self) -> None:
        box = self._list_box
        if self.material_bar.isVisible():
            self.material_bar.adjustSize()
            self.material_bar.move(box.width() - self.material_bar.width() - 28, box.height() - self.material_bar.height() - 14)
            self.material_bar.raise_()
        if self.material_edit.isVisible():
            self.material_edit.adjustSize()
            self.material_edit.move(box.width() - self.material_edit.width() - 14, int(box.height() * 0.38))
            self.material_edit.raise_()
        if self.material_fab.isVisible():
            self.material_fab.adjustSize()
            x0 = self.table.mapTo(box, self.table.rect().topLeft()).x()
            self.material_fab.move(x0 + 20, box.height() - self.material_fab.height() - 14)
            self.material_fab.raise_()

    def _rebuild_summary(self) -> None:
        """Summary / Details pages are laid out differently in the Material look, so they are built again."""
        mat = theme.current_style == "material"
        old_s, old_d = self.summary_page, self.details_page
        si, di = self.tabs.indexOf(old_s), self.tabs.indexOf(old_d)
        cur = self.tabs.currentWidget()
        self.summary_page = self._build_summary()          # builds self.g first, the details grid adds to it
        self.details_page = self._build_details_page()
        for idx, page, key in ((di, self.details_page, "tab_details"),
                               (si, self.summary_page, "tab_state" if mat else "tab_summary")):
            self.tabs.removeTab(idx)
            self.tabs.insertTab(idx, page, t(key))
            self._tab_icon(idx)
        self.tabs.setTabVisible(di, mat)
        if cur is old_s:
            self.tabs.setCurrentIndex(si)
        elif cur is old_d or cur is None:
            self.tabs.setCurrentIndex(si)
        else:
            self.tabs.setCurrentWidget(cur)
        for old in (old_s, old_d):
            old.setParent(None)                            # kept alive: theme-icon callbacks still point at them
        self._old_pages = getattr(self, "_old_pages", []) + [old_s, old_d]
        self.refresh_details()

    def _show_drop_hint(self, on: bool):
        if not on:
            self.drop_hint.hide()
            return
        ic = qta.icon("fa6s.file-arrow-down", color=C["primary"]).pixmap(40, 40)
        from PySide6.QtCore import QBuffer, QIODevice
        buf = QBuffer(); buf.open(QIODevice.WriteOnly); ic.save(buf, "PNG")
        img = bytes(buf.data().toBase64()).decode()
        self.drop_hint.setText(f'<img src="data:image/png;base64,{img}"><br>'
                               f'<span style="font-size:15pt; font-weight:600; color:{C["primary_text"]}">{t("drop_here")}</span><br>'
                               f'<span style="color:{C["secondary"]}">{t("drop_hint")}</span>')
        bg = QColor(C["primary_subtle"]); bg.setAlpha(225)
        self.drop_hint.setStyleSheet(f"background: rgba({bg.red()},{bg.green()},{bg.blue()},{bg.alpha()});"
                                     f"border: 2px dashed {C['primary']}; border-radius: 12px;")
        self.drop_hint.setGeometry(self._list_box.rect().adjusted(8, 8, -8, -8))
        self.drop_hint.raise_()
        self.drop_hint.show()

    # ── filter sidebar ─────────────────────────────────────────
    def set_sidebar(self, on: bool):
        """The sidebar replaces the status buttons + drop-downs (one set of filters at a time)."""
        self.cfg["sidebar"] = on
        self.sidebar.setVisible(on)
        self.side_box.setVisible(on and self._clean_on)
        self.pill_bar.setVisible(not on)
        self.sb_btn.setChecked(on)
        self.sidebar.reset()
        self.pills["all"].setChecked(True)
        for cb in (self.cat_combo, self.tag_combo, self.tracker_combo):
            cb.setCurrentIndex(0)
        self.proxy.state, self.proxy.category, self.proxy.tag, self.proxy.tracker = "all", "", "", ""
        self.proxy.set_sidebar(self.sidebar.active if on else None)

    def _sidebar_keys(self, sec: str, key: str) -> list[str]:
        from .panels import sidebar_match
        act = {"status": "all", "category": "", "tag": "", "tracker": ""}
        act[sec] = key
        return [r.key for r in self.model.rows if sidebar_match(r, act)]

    def _refresh_sidebar(self, rows):
        """Counts every tick; the all-time per-tracker totals every 5 s (they ask every torrent)."""
        import time as _time
        now = _time.monotonic()
        if now - getattr(self, "_tr_totals_at", 0) >= 5:
            self._tr_totals_at = now
            try:
                self.sidebar.set_tracker_totals(self.engine.tracker_totals(),
                                                self.cfg.get("sidebar_tr_stats", True))
            except Exception:
                pass
        self.sidebar.refresh(rows, [c["name"] for c in self.cfg.get("categories", [])],
                             self.engine.all_tags())

    def _sidebar_action(self, what: str, sec: str, key: str):
        if what == "hide":
            self.set_sidebar(False)
        elif what == "tr_stats":
            self.cfg["sidebar_tr_stats"] = not self.cfg.get("sidebar_tr_stats", True)
            config.save(self.cfg)
            self._tr_totals_at = 0
            self._refresh_sidebar(self.model.rows)
        elif what in ("start", "pause", "stop"):
            keys = self._sidebar_keys(sec, key)
            if what == "start":
                self.start_keys(keys)
            else:
                for k in keys:
                    (self.engine.pause if what == "pause" else self.engine.stop)(k)
                self.tick()
        elif what == "cat_new":
            name, ok = QInputDialog.getText(self, t("set_grp_cats"), t("cat_prompt"))
            name = name.strip()
            if ok and name and name not in [c["name"] for c in self.cfg.get("categories", [])]:
                self.cfg.setdefault("categories", []).append({"name": name, "path": ""})
                config.save(self.cfg)
                self.refresh_category_combo()
                self.tick()
        elif what == "cat_del":
            if QMessageBox.question(self, APP_TITLE, t("sb_cat_del_q", key)) == QMessageBox.Yes:
                self.cfg["categories"] = [c for c in self.cfg.get("categories", []) if c.get("name") != key]
                config.save(self.cfg)
                for r in self.model.rows:
                    if r.category == key:
                        self.engine.set_category(r.key, "")
                self.refresh_category_combo()
                self.tick()
        elif what == "tag_del":
            if QMessageBox.question(self, APP_TITLE, t("sb_tag_del_q", key)) == QMessageBox.Yes:
                self.cfg["tags"] = [g for g in self.cfg.get("tags", []) if g != key]
                config.save(self.cfg)
                for r in self.model.rows:
                    if key in r.tags:
                        self.engine.set_tags(r.key, [g for g in r.tags if g != key])
                self.tick()

    # Summary layout: (left key, right key) per row, like BitComet's two-column summary
    SUM_TRANSFER = [("gen_active", "gen_eta"), ("gen_downloaded", "gen_uploaded"),
                    ("gen_dl_speed", "gen_ul_speed"), ("gen_dl_limit", "gen_ul_limit"),
                    ("gen_ratio", "gen_conn"), ("gen_seed_limits", None)]
    SUM_BASIC = [("gen_name", "gen_tags"), ("gen_path", "gen_cat"), ("gen_size", "gen_left"),
                 ("gen_hash1", "gen_piece_info"), ("gen_hash2", "gen_files"),
                 ("gen_added", "gen_creator"), ("gen_completed", "gen_created"),
                 ("gen_tracker", "gen_private"), ("gen_error", "gen_hnr"), ("gen_comment", None)]
    GEN_ICONS = {"gen_path": ("fa6s.folder-open", "warning"), "gen_size": ("fa6s.hard-drive", "secondary"),
                 "gen_downloaded": ("fa6s.arrow-down", "primary"), "gen_uploaded": ("fa6s.arrow-up", "success"),
                 "gen_ratio": ("fa6s.scale-balanced", "purple"), "gen_tracker": ("fa6s.server", "info"),
                 "gen_error": ("fa6s.circle-exclamation", "danger"),
                 "gen_active": ("fa6s.stopwatch", "teal"), "gen_added": ("fa6s.calendar-plus", "primary"),
                 "gen_completed": ("fa6s.calendar-check", "success"), "gen_private": ("fa6s.lock", "orange"),
                 "gen_creator": ("fa6s.wrench", "secondary"), "gen_hash1": ("fa6s.fingerprint", "purple"),
                 "gen_hash2": ("fa6s.fingerprint", "pink"), "gen_piece_info": ("fa6s.cubes", "orange"),
                 "gen_files": ("fa6s.copy", "info"), "gen_created": ("fa6s.calendar", "secondary"),
                 "gen_comment": ("fa6s.comment", "teal"), "gen_hnr": ("fa6s.shield-halved", "warning"),
                 "gen_tags": ("fa6s.hashtag", "teal"), "gen_cat": ("fa6s.tag", "purple"),
                 "gen_eta": ("fa6s.hourglass-half", "info"), "gen_dl_speed": ("fa6s.gauge-high", "primary"),
                 "gen_ul_speed": ("fa6s.gauge-high", "success"), "gen_dl_limit": ("fa6s.sliders", "primary"),
                 "gen_ul_limit": ("fa6s.sliders", "success"), "gen_conn": ("fa6s.users", "info"),
                 "gen_name": ("fa6s.file", "secondary"), "gen_left": ("fa6s.download", "primary"),
                 "gen_seed_limits": ("fa6s.hand", "danger")}

    def _sum_grid(self, rows) -> QWidget:
        if theme.current_style == "material":
            wide = {"gen_name", "gen_path", "gen_hash1", "gen_hash2", "gen_tracker", "gen_comment", "gen_error",
                    "gen_seed_limits"}
            items = []
            for k in (k for pair in rows for k in pair if k):
                cell = QWidget()
                cl = QVBoxLayout(cell)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.setSpacing(3)
                lab = QLabel(t(k).upper())
                lab.setObjectName("rowLbl")
                val = _ElideLabel() if k in ("gen_hash1", "gen_hash2") else QLabel()
                val.setObjectName("rowVal")
                if k not in ("gen_hash1", "gen_hash2"):
                    val.setWordWrap(True)
                val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                cl.addWidget(lab)
                if k == "gen_seed_limits":
                    vr = QHBoxLayout()
                    vr.setSpacing(8)
                    vr.addWidget(val, 1)
                    pen = QToolButton()
                    pen.setObjectName("iconBtn")
                    pen.setCursor(Qt.PointingHandCursor)
                    pen.setIconSize(QSize(16, 16))
                    pen.setToolTip(t("material_edit"))
                    pen.clicked.connect(lambda _=False: self.properties_dialog())
                    self._themed_icon(pen.setIcon, "fa6s.pencil", "primary")
                    vr.addWidget(pen)
                    cl.addLayout(vr)
                else:
                    cl.addWidget(val)
                items.append((cell, k in wide))
                self.g[k] = val
            return _ResponsiveGridWidget(items)

        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(5)
        for r, pair in enumerate(rows):
            for side, k in enumerate(pair):
                if not k:
                    continue
                lab = QLabel(t(k))
                lab.setObjectName("rowLbl")
                ic = QLabel()
                self._themed_icon(lambda q, ic=ic: ic.setPixmap(q.pixmap(14, 14)), *self.GEN_ICONS[k])
                lab_w = QWidget()
                lb = QHBoxLayout(lab_w)
                lb.setContentsMargins(0, 0, 0, 0)
                lb.setSpacing(7)
                lb.addWidget(ic)
                lb.addWidget(lab)
                lb.addStretch()
                val = QLabel()
                val.setObjectName("rowVal")
                val.setTextInteractionFlags(Qt.TextSelectableByMouse)
                val.setMinimumWidth(40)
                grid.addWidget(lab_w, r, side * 2)
                grid.addWidget(val, r, side * 2 + 1)
                self.g[k] = val
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 2)
        return w

    def _build_summary(self) -> QWidget:
        if theme.current_style == "clean":
            return self._build_clean_summary()
        self.g: dict[str, QLabel] = {}
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(16, 10, 16, 10)
        v.setSpacing(4)
        top = QVBoxLayout() if theme.current_style == "material" else QHBoxLayout()   # narrow pane: stack
        top.setSpacing(8 if theme.current_style == "material" else 18)
        speed = QVBoxLayout()
        speed.setSpacing(2)
        cap = QLabel(t("sum_speed_cap")); cap.setObjectName("rowLbl")
        self.sum_speed = QLabel("—")
        self.sum_speed.setStyleSheet(f'font-family:"{theme.TITLE_FONT}"; font-size: 15pt; font-weight: 600;')
        speed.addWidget(cap)
        speed.addWidget(self.sum_speed)
        speed.addStretch()
        top.addLayout(speed)
        self.sum_graph = SpeedGraph(compact=True)
        self.sum_graph.setFixedSize(280, 78)
        top.addWidget(self.sum_graph)
        bars = QGridLayout()
        bars.setHorizontalSpacing(12)
        bars.setVerticalSpacing(10)
        self.sum_states = details.StateBar()
        self.sum_avail = details.AvailBar()
        self.sum_copies = QLabel(); self.sum_copies.setObjectName("meta")
        self.sum_have = QLabel(); self.sum_have.setObjectName("meta")
        for r, (key, bar, note) in enumerate((("gen_pieces_done", self.sum_states, self.sum_have),
                                              ("gen_avail", self.sum_avail, self.sum_copies))):
            lab = QLabel(t(key)); lab.setObjectName("rowLbl")
            bars.addWidget(lab, r, 0)
            bars.addWidget(bar, r, 1)
            bars.addWidget(note, r, 2)
        bars.setColumnStretch(1, 1)
        top.addLayout(bars, 1)
        v.addLayout(top)
        material = theme.current_style == "material"
        self._sum_style = theme.current_style
        if not material:
            v.addWidget(_section(t("sec_transfer"), "fa6s.right-left", "primary"))
        v.addWidget(self._sum_grid(self.SUM_TRANSFER))
        if not material:
            v.addWidget(_section(t("sec_basic"), "fa6s.circle-info", "info"))
            v.addWidget(self._sum_grid(self.SUM_BASIC))
        v.addStretch()
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(inner)
        return sc

    def _build_details_page(self) -> QWidget:
        """Material look: 'Details' (name, path, hash, comment, dates) is its own tab, 'State' keeps
        the numbers. Other looks keep one Summary page, so this page stays empty and its tab is hidden."""
        if theme.current_style != "material":
            return QWidget()
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(16, 10, 16, 10)
        v.addWidget(self._sum_grid(self.SUM_BASIC))
        v.addStretch()
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(inner)
        return sc

    def _build_details(self) -> QFrame:
        box = card()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(1, 6, 1, 1)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("pillTabs")
        self._tab_icons: list[str] = []
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)

        self.summary_page = self._build_summary()
        self.details_page = self._build_details_page()
        self.files_tbl = widgets.FilesView()
        self.files_tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files_tbl.customContextMenuRequested.connect(self.files_menu)
        self.files_tbl.itemDoubleClicked.connect(lambda it, _c: self.files_tbl.key and it.data(0, Qt.UserRole) is not None
                                                 and self.view_file(self.files_tbl.key, it.data(0, Qt.UserRole)))
        self.tr_tbl = widgets.TrackersView()
        self.tr_tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tr_tbl.customContextMenuRequested.connect(self.trackers_menu)

        self.peers_tbl = self._mk_table(PEER_COLS, stretch=2)
        self.peers_tbl.doubleClicked.connect(self._peer_double_click)
        for c, w in enumerate((170, 150, 0, 80, 130, 95, 105, 105, 95, 90, 100, 100, 80, 100, 95)):
            if w:
                self.peers_tbl.setColumnWidth(c, w)
        self.peers_tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.peers_tbl.setColumnWidth(2, 170)
        self.peers_tbl.setItemDelegateForColumn(4, details.PeerPiecesDelegate(self.peers_tbl))
        self.peers_tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.peers_tbl.customContextMenuRequested.connect(self.peers_menu)
        self.peers_tbl.setIconSize(QSize(20, 15))
        self.peers_page = QWidget()
        pl = QVBoxLayout(self.peers_page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        self.peers_summary = QLabel()           # "peers by country" strip with flags
        self.peers_summary.setObjectName("meta")
        self.peers_summary.setTextFormat(Qt.RichText)
        self.peers_summary.setContentsMargins(14, 8, 14, 8)
        self.peers_summary.setWordWrap(True)
        self.peers_add_btn = QPushButton("+  " + t("peer_add"))
        self.peers_add_btn.setObjectName("materialTonal")
        self.peers_add_btn.setCursor(Qt.PointingHandCursor)
        self.peers_add_btn.clicked.connect(lambda: (self.selected_keys() or [None])[0]
                                           and self.add_peer_dialog(self.selected_keys()[0]))
        self.peers_add_btn.hide()
        pl.addWidget(self.peers_add_btn)
        pl.addWidget(self.peers_summary)
        pl.addWidget(self.peers_tbl, 1)

        self.task_log = details.TaskLogView()
        self.piece_map = details.PieceMapView()
        self.piece_map.grid.style = self.cfg.get("piecemap_style", "grid")

        self.graph_page = QWidget()
        sl = QVBoxLayout(self.graph_page)
        sl.setContentsMargins(12, 8, 12, 8)
        top = QHBoxLayout()
        self.graph_title = QLabel(); self.graph_title.setObjectName("meta")
        top.addWidget(self.graph_title)
        top.addStretch()
        self.range_combo = QComboBox()
        for m in (5, 30, 60):
            self.range_combo.addItem(t("gr_range", m), m * 60)
        self.range_combo.currentIndexChanged.connect(
            lambda _: (setattr(self.graph, "span", self.range_combo.currentData()), self.graph.update()))
        top.addWidget(self.range_combo)
        sl.addLayout(top)
        self.graph = SpeedGraph()
        self.g_hist = (self.graph.down, self.graph.up)      # global history; torrents keep their own
        self.t_hist: dict[str, tuple[deque, deque]] = {}
        sl.addWidget(self.graph, 1)
        self.stats_view = StatsView()
        self.log = LogView()

        mat = theme.current_style == "material"
        for w, key, ic in ((self.details_page, "tab_details", "fa6s.file-lines"),
                           (self.summary_page, "tab_state" if mat else "tab_summary", "fa6s.square-check"),
                           (self.files_tbl, "tab_files", "fa6s.folder-tree"),
                           (self.tr_tbl, "tab_trackers", "fa6s.server"),
                           (self.peers_page, "tab_peers", "fa6s.users"),
                           (self.task_log, "tab_tasklog", "fa6s.circle-info"),
                           (self.piece_map, "tab_piecemap", "fa6s.chart-pie"),
                           (self.graph_page, "tab_graph", "fa6s.chart-line"),
                           (self.stats_view, "tab_stats", "fa6s.chart-simple"),
                           (self.log, "tab_globallog", "fa6s.list")):
            i = self.tabs.addTab(w, t(key))
            self._tab_icons.append(ic)
            self._themed_icon(lambda q, i=i: self._tab_icon(i), ic)
        self.tabs.setTabVisible(self.tabs.indexOf(self.details_page), mat)
        self.tabs.setCurrentIndex(self.tabs.indexOf(self.summary_page))
        self.tabs.currentChanged.connect(lambda _: self.refresh_details())
        self.tabs.currentChanged.connect(lambda _: [self._tab_icon(i) for i in range(len(self._tab_icons))])
        self.tabs.currentChanged.connect(lambda _: self._clean_tabs())
        self._build_tab_more()
        lay.addWidget(self.tabs)
        return box

    def _tab_icon(self, i: int):
        """Pill tabs: the selected one is a blue pill, so its icon turns white."""
        if theme.current_style == "clean":             # words only
            self.tabs.setTabIcon(i, QIcon())
            return
        on = i == self.tabs.currentIndex()
        self.tabs.setTabIcon(i, qta.icon(self._tab_icons[i], color=(C["primary"] if theme.current_style == "material" else "#ffffff") if on else C["secondary"]))

    def _mk_table(self, keys, stretch):
        w = QTableWidget(0, len(keys))
        w.setHorizontalHeaderLabels([t(k) for k in keys])
        w.verticalHeader().hide()
        w.verticalHeader().setDefaultSectionSize(30)
        w.setShowGrid(False)
        w.setFocusPolicy(Qt.NoFocus)
        w.setEditTriggers(QAbstractItemView.NoEditTriggers)
        w.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = w.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(stretch, QHeaderView.Stretch)
        return w

    TRAY_LIMITS = (0, 100, 500, 1024, 2048, 5120, 10240)      # KiB/s

    def _build_tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self._fill_tray_menu)
        self._fill_tray_menu()
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda r: self.show_normal() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    def _fill_tray_menu(self):
        """Rebuilt on every open so the check marks show the current limits."""
        m = self.tray_menu
        m.clear()
        m.addAction(icon("fa6s.window-maximize"), t("show"), self.show_normal)
        m.addAction(icon("fa6s.plus"), t("add_torrent"), self.add_torrent_dialog)
        m.addSeparator()
        for key, cfg_key, ico in (("tray_dl", "dl_limit", "fa6s.arrow-down"), ("tray_ul", "ul_limit", "fa6s.arrow-up")):
            sub = m.addMenu(icon(ico), t(key))
            cur = int(self.cfg.get(cfg_key, 0))
            for kib in self.TRAY_LIMITS:
                a = sub.addAction(t("tray_unlimited") if kib == 0 else fmt_size(kib * 1024).replace(".00", "") + "/s")
                a.setCheckable(True)
                a.setChecked(kib == cur)
                a.triggered.connect(lambda _=False, k=cfg_key, v=kib: self.set_limit(k, v))
        a = m.addAction(icon("mdi6.tortoise", "success"), t("alt_menu") + "\tCtrl+T")
        a.setCheckable(True)
        a.setChecked(bool(self.cfg.get("alt_on")))
        a.toggled.connect(self.set_alt)
        m.addSeparator()
        a = m.addAction(icon("fa6s.gauge-high"), t("mini_toggle"))
        a.setCheckable(True)
        a.setChecked(self.mini is not None and self.mini.isVisible())
        a.toggled.connect(self.set_mini)
        pw = m.addMenu(icon("fa6s.power-off"), t("pw_menu"))
        for kind in ("none", "sleep", "hibernate", "shutdown"):
            act = pw.addAction(t("pw_" + kind))
            act.setCheckable(True)
            act.setChecked(self.after_done == kind)
            act.triggered.connect(lambda _=False, k=kind: self.set_after_done(k))
        m.addSeparator()
        m.addAction(icon("fa6s.stop", "danger"), t("tray_pause_all"), lambda: self._all(self.engine.stop))
        m.addAction(icon("fa6s.play", "success"), t("tray_resume_all"), lambda: self._all(self.engine.resume))
        m.addSeparator()
        m.addAction(icon("fa6s.power-off", "danger"), t("quit"), self.request_quit)

    # ── mini widget / power / taskbar ──────────────────────────
    def set_mini(self, on: bool):
        if on and self.mini is None:
            self.mini = MiniWidget(self)
            pos = self.cfg.get("mini_pos")
            geo = QGuiApplication.primaryScreen().availableGeometry()
            if pos and any(sc.availableGeometry().contains(QPoint(*pos)) for sc in QGuiApplication.screens()):
                self.mini.move(*pos)
            else:
                self.mini.move(geo.right() - self.mini.width() - 24, geo.bottom() - self.mini.height() - 24)
        if self.mini is not None:
            self.mini.setVisible(on)
        if self.cfg.get("mini_widget") != on:
            self.cfg["mini_widget"] = on
            config.save(self.cfg)

    def set_after_done(self, kind: str):
        self.after_done = kind
        self._had_dl = any(r.state in ("downloading", "metadata") for r in self.model.rows)
        if kind == "none":
            self.power_pill.hide()
            self._fit_toolbar()
            if self._countdown is not None:
                self._countdown.close()
        else:
            self.power_pill.setText(t("pw_pill_" + kind))
            self.power_pill.show()
            self._fit_toolbar()
            self.log_event("system", t("pw_armed", t("pw_" + kind)))

    def _tick_extras(self, rows, down: int, up: int):
        dl = [r for r in rows if r.state in ("downloading", "metadata")
              or (r.state == "tracker_error" and r.progress < 1)]
        # no sleep while downloading (optionally while seeding with traffic)
        need = bool(dl) and self.cfg.get("keep_awake", True) or bool(self.cfg.get("keep_awake_seed") and up > 0)
        if need != self._awake:
            winint.keep_awake(need)
            self._awake = need
        # speeds in the title = taskbar button tooltip
        title = APP_TITLE
        if self.cfg.get("speed_in_title", True) and (down > 0 or up > 0):
            title = f"↓ {fmt_size(down)}/s  ↑ {fmt_size(up)}/s — {APP_TITLE}"
        if self.windowTitle() != title:
            self.setWindowTitle(title)
        # taskbar button progress
        if self.taskbar.ok:
            if dl:
                total = sum(r.size for r in dl) or 1
                done = sum(int(r.size * r.progress) for r in dl)
                bad = any(r.state == "tracker_error" for r in dl)
                st = (winint.TBPF_ERROR if bad else winint.TBPF_NORMAL, done * 1000 // total)
            else:
                st = (winint.TBPF_NOPROGRESS, 0)
            if st != self._tb_state:
                self._tb_state = st
                self.taskbar.set(int(self.winId()), st[0], st[1], 1000)
        if self.mini is not None and self.mini.isVisible():
            self.mini.push(down, up)
        # disk space
        while self.engine.space_events:
            kind, name, free = self.engine.space_events.pop(0)
            msg = t("space_" + kind, name, fmt_size(free))
            self.log_event("error" if kind == "paused" else "torrent", msg)
            if kind == "paused":
                self.notify(msg, "", folder=False, kind="warning")
        # power action once everything is downloaded
        if self.after_done != "none":
            if dl:
                self._had_dl = True
            elif self._had_dl and self._countdown is None:
                self._start_power_countdown()

    def _start_power_countdown(self, seconds: int = 60):
        kind = self.after_done
        box = QMessageBox(QMessageBox.Warning, APP_TITLE, "", QMessageBox.NoButton, self)
        now_btn = box.addButton(t("pw_now"), QMessageBox.AcceptRole)
        box.addButton(t("pw_cancel"), QMessageBox.RejectRole)
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        left = [seconds]

        def fire():
            timer.stop()
            box.done(0)
            self._countdown = None
            self.set_after_done("none")
            self.log_event("system", t("pw_fired", t("pw_" + kind)))
            try:
                self.engine.save_all()
                winint.power_action(kind)
            except Exception as e:
                self.log_event("error", str(e))

        def step():
            left[0] -= 1
            if left[0] <= 0:
                fire()
            else:
                box.setText(t("pw_countdown", t("pw_" + kind), left[0]))

        def closed(_):
            timer.stop()
            if self._countdown is box:
                self._countdown = None
                if box.clickedButton() is now_btn:
                    fire()
                else:
                    self.set_after_done("none")

        timer = QTimer(box)
        timer.timeout.connect(step)
        box.setText(t("pw_countdown", t("pw_" + kind), seconds))
        box.finished.connect(closed)
        self._countdown = box
        timer.start(1000)
        self.show_normal()
        box.show()

    def _run_done_action(self, key: str):
        row = next((r for r in self.engine.rows() if r.key == key), None)
        if row is None:
            return
        full = os.path.join(row.save_path, row.name)
        if self.cfg.get("done_open_folder"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(row.save_path))
        if self.cfg.get("done_convert"):
            from . import apps
            if apps.find("convert"):
                try:
                    vids = apps.ready_media(self.engine, key)["video"]
                except Exception:
                    vids = []
                if vids and self.send_to_app("convert", vids):
                    self.toast("success", apps.title("convert"),
                               t("app_sent", apps.title("convert"), row.name))
        cmd = self.cfg.get("done_cmd", "").strip()
        if cmd:
            import subprocess
            for ph, val in (("%N", row.name), ("%F", full), ("%D", row.save_path), ("%H", row.key), ("%L", row.category)):
                cmd = cmd.replace(ph, val)
            try:
                subprocess.Popen(cmd, shell=True, creationflags=0x08000000 if winint.IS_WIN else 0)
                self.log_event("system", t("done_cmd_run", cmd))
            except Exception as e:
                self.log_event("error", t("done_cmd_fail", e))

    def set_limit(self, cfg_key: str, kib: int):
        self.cfg[cfg_key] = kib
        config.save(self.cfg)
        self.engine.apply_settings(self.cfg)
        self._sched_state = None               # schedule re-applies its own limits if active

    def _all(self, fn):
        for k in list(self.engine.handles):
            fn(k)
        self.tick()

    # ── updates ────────────────────────────────────────────────
    UPDATE_EVERY = 6 * 3600     # also re-checked while running: the client usually lives in the tray for days

    def _maybe_check_updates(self):
        import time as _time
        from . import updater as _upd
        if self.cfg.get("check_updates", True) and _upd.can_self_update() \
                and _time.time() - self.cfg.get("last_update_check", 0) > self.UPDATE_EVERY:
            self.check_updates()

    def check_updates(self, manual: bool = False):
        import threading
        import time as _time
        from . import updater

        def work():
            try:
                self._update_result = ("ok", updater.check(), manual)
            except Exception as e:
                self._update_result = ("error", str(e), manual)
        self.cfg["last_update_check"] = int(_time.time())
        config.save(self.cfg)
        threading.Thread(target=work, daemon=True).start()

    def _handle_update_result(self):
        kind, val, manual = self._update_result
        self._update_result = None
        if kind == "error":
            self.log_event("error", t("upd_error", val))
            if manual:
                QMessageBox.warning(self, t("upd_title"), t("upd_error", val))
        elif val:
            self.update_info = val
            self.update_pill.setText(t("upd_available", val["version"]))
            self.update_pill.show()
            self._fit_toolbar()
            self.log_event("system", t("upd_available", val["version"]))
            if manual:
                self.show_update()
            elif self.cfg.get("update_notified") != val["version"]:
                self.cfg["update_notified"] = val["version"]       # one toast per new version
                config.save(self.cfg)
                text = t("upd_available", val["version"])
                shown = (self.cfg.get("toasts", True) and self.notifier.available
                         and self.notifier.show(APP_TITLE, text, [(t("upd_install"), "update:")]))
                if not shown and self.tray.isVisible():
                    self.tray.showMessage(APP_TITLE, text, app_icon(), 8000)
        elif manual:
            QMessageBox.information(self, t("upd_title"), t("upd_none", VERSION))

    def show_update(self):
        info = getattr(self, "update_info", None)
        if not info:
            return
        from .updater import can_self_update
        if not can_self_update():           # portable / source run: just open the release page
            QDesktopServices.openUrl(QUrl(info["page"]))
            return
        d = UpdateDialog(info, self)
        if d.exec() and d.path:
            self.quit(installer=d.path)

    # ── theme ──────────────────────────────────────────────────
    def retheme(self):
        widgets.clear_cache()
        self._sync_card_mode()
        if hasattr(self, "files_tbl"):
            self.files_tbl.retheme()
        for setter, name, key in self._themed:
            setter(icon(name, key))
        for k in self.kpis:
            k.retheme()
        self._fit_toolbar()
        self.empty_ico.setStyleSheet(f"background:{C['tertiary_bg']}; border-radius: 16px;")
        dark = theme.current_name == "dark"
        self.theme_btn.setIcon(icon("fa6s.sun" if dark else "fa6s.moon", "head_ic"))
        self._apply_backdrop(dark)
        self.table.viewport().update()
        self._update_pause_btn()
        self.sidebar._keys = {k: [] for k in self.sidebar._keys}     # rebuild with icons in the new colours
        self.sidebar.retheme()
        self._tr_totals_at = 0
        self._refresh_sidebar(self.model.rows)

    def _apply_backdrop(self, dark: bool):
        """Mica behind the window in the Windows 11 style, otherwise the title bar in the page colour."""
        if theme.mica_window:
            on = theme.mica_active()
            if winint.set_mica(int(self.winId()), dark, on) and on:
                return
            if on:                                   # Windows refused Mica: keep an opaque page
                theme.mica_wanted = False
                theme.apply(QApplication.instance(), self.cfg.get("theme", "system"),
                            self.cfg.get("ui_style", "soft"))
        winint.set_title_bar(int(self.winId()), dark, C["page_bg"], C["emphasis"])

    def toggle_theme(self):
        self.cfg["theme"] = "light" if theme.current_name == "dark" else "dark"
        config.save(self.cfg)
        theme.apply(QApplication.instance(), self.cfg["theme"], self.cfg.get("ui_style", "soft"))
        self.retheme()

    # ── helpers ────────────────────────────────────────────────
    def selected_keys(self) -> list[str]:
        return [_row_of(idx).key for idx in self.table.selectionModel().selectedRows()]

    def visible_keys(self) -> list[str]:
        """Torrents shown under the current filter / search."""
        return [_row_of(self.proxy.index(r, 0)).key for r in range(self.proxy.rowCount())]

    def _each(self, fn, all_if_none: bool = False):
        """Run fn on the selected torrents; Start / Pause with nothing selected act on all shown."""
        keys = self.selected_keys() or (self.visible_keys() if all_if_none else [])
        for k in keys:
            fn(k)
        self.tick()

    def start_selected(self, all_if_none: bool = False):
        keys = self.selected_keys() or (self.visible_keys() if all_if_none else [])
        self.start_keys(keys)

    def start_keys(self, keys: list[str]):
        """Start; torrents whose files are missing stay stopped and the user is asked what to do."""
        failed = [k for k in keys if not self.engine.resume(k)]
        self.tick()
        if not failed:
            return
        rows = {r.key: r for r in self.model.rows}
        if len(failed) > 1:
            QMessageBox.warning(self, t("miss_start_title"), t("miss_start_n", len(failed)))
            return
        r = rows.get(failed[0])
        if r is None:
            return
        from .swal import Swal
        pick = Swal(self, "warning", t("miss_start_title"), t("miss_start", r.name, r.missing),
                    [(t("miss_locate"), "primary"), (t("miss_redl"), "danger"), (t("cancel"), "")],
                    default=0, cancel=2).exec()
        if pick == 0:
            self.locate_keys([r.key])
        elif pick == 1:
            # whatever is still there counts; the rest downloads again
            self.engine.recheck(r.key)
            self.engine.opts.setdefault(r.key, {})["start_after_check"] = True
            self.tick()

    def recheck_selected(self):
        keys = self.selected_keys()
        if not keys:
            return
        if QMessageBox.question(self, t("rc_title"), t("rc_q", len(keys))) != QMessageBox.Yes:
            return
        for k in keys:
            self.engine.recheck(k)
        self.tick()

    def locate_keys(self, keys: list[str]):
        """Set files location: the files were moved by hand — point the torrent(s) at them."""
        rows = {r.key: r for r in self.model.rows}
        for k in keys:
            r = rows.get(k)
            if r is None:
                continue
            start = r.missing or r.save_path
            while start and not os.path.isdir(start):
                parent = os.path.dirname(start)
                start = "" if parent == start else parent
            d = QFileDialog.getExistingDirectory(self, t("loc_title", r.name), start)
            if not d:
                continue
            d = os.path.normpath(d)
            # picked the torrent's own folder instead of the one that holds it — take its parent
            if os.path.basename(d) == r.name and not os.path.exists(os.path.join(d, r.name)):
                d = os.path.dirname(d)
            self.engine.locate(k, d)
            self.log_event("torrent", t("loc_started", r.name, d))
        self.tick()

    def select_all(self):
        self.table.setFocus()
        self.table.selectAll()

    def _log_startup(self):
        import libtorrent as lt
        self.log_event("system", t("log_started", APP_TITLE, VERSION))
        self.log_event("system", f"libtorrent {lt.__version__}, Python {platform.python_version()}, "
                                 f"{platform.system()} {platform.release()} ({platform.version()})")
        try:
            import psutil
            ram = fmt_size(psutil.virtual_memory().total)
        except Exception:
            ram = "—"
        self.log_event("system", f"CPU: {platform.processor() or platform.machine()}, {os.cpu_count()} threads, RAM: {ram}")
        self.log_event("system", f"{t('st_cfg')}: {config.data_dir()}")

    def log_event(self, kind: str, text: str):
        self.log.add(kind, text)

    # ── adding ─────────────────────────────────────────────────
    def add_item(self, item: str):
        """Path to .torrent or magnet URI (dialog, drag & drop, command line, Explorer)."""
        import libtorrent as lt
        is_magnet = item.startswith("magnet:")
        try:
            save_path, paused, prios, category, renames, task = None, False, None, "", {}, None
            seq = first_last = None            # None = the defaults from Settings → Tasks
            ti = None if is_magnet else lt.torrent_info(item)
            cross = self.engine.find_cross(ti) if ti is not None and self.cfg.get("cross_seed", True) else None
            rule = self.engine.rule_for_magnet(item) if is_magnet else self.engine.rule_for_file(item)
            rule_path = self.engine.rule_path(rule)
            if self.cfg.get("show_add_dialog", True):
                if is_magnet:
                    atp = lt.parse_magnet_uri(item)
                    ihs = atp.info_hashes
                    ih = (ihs.v1 if ihs.has_v1() else ihs.v2).to_bytes()[:20]
                    d = AddTorrentDialog(self.cfg, atp.name or item[:80], None, self,
                                         scrape_src=(list(atp.trackers), ih), rule=rule, rule_path=rule_path)
                else:
                    ihs = ti.info_hashes()
                    ih = (ihs.v1 if ihs.has_v1() else ihs.v2).to_bytes()[:20]
                    d = AddTorrentDialog(self.cfg, ti.name(), ti, self, cross=cross,
                                         scrape_src=([tr.url for tr in ti.trackers()], ih),
                                         meta=_torrent_meta(item), rule=rule, rule_path=rule_path)
                self.show_normal()
                if not d.exec():
                    return
                save_path, paused, prios = d.path.text().strip() or None, d.start_paused, d.priorities()
                renames = d.renames()
                task = d.task()
                seq, first_last = d.sequential(), d.first_last()
                for idx, new_path in renames.items():      # the existing-files check below sees the new names
                    ti.rename_file(idx, new_path)
                category = d.cat.currentData() or ""
                if not d.use_cross():
                    cross = None
            elif rule:
                save_path, category = rule_path or None, self.engine.rule_category(rule)
            seed_mode = False
            if not cross and ti is not None:
                # files of this torrent already in the folder: check them, or trust them as complete
                folder = save_path or self.cfg.get("save_path") or os.path.expanduser("~/Downloads")
                have, total, got, full = self.engine.existing_files(ti, folder)
                if have:
                    from .swal import Swal
                    text = t("ex_text", have, total, fmt_size(got), folder)
                    btns = [(t("ex_check"), "primary")] + ([(t("ex_seed"), "")] if full else []) + [(t("cancel"), "")]
                    if full:
                        text += "\n\n" + t("ex_seed_hint")
                    self.show_normal()
                    pick = Swal(self, "question", t("ex_title"), text, btns, default=0, cancel=len(btns) - 1).exec()
                    if full and pick == 1:
                        seed_mode = True
                    elif pick != 0:
                        return
            if cross:
                key = self.engine.add_cross(item, cross, paused=paused)
                self.log_event("torrent", t("cross_found", cross["name"]))
            elif is_magnet:
                key = self.engine.add_magnet(item, save_path=save_path, paused=paused,
                                             sequential=seq, first_last=first_last)
            else:
                key = self.engine.add_torrent_file(item, save_path=save_path, paused=paused, file_priorities=prios,
                                                   seed_mode=seed_mode, renames=renames, task=task,
                                                   sequential=seq, first_last=first_last)
            if category:
                self.engine.set_category(key, category)
            self.engine.apply_rule(key, rule, category=False)      # tags; the category is what the window said
            if not cross:
                used = save_path or self.cfg.get("save_path", "")
                remember_path(self.cfg, used)
                config.save(self.cfg)
            if is_magnet:
                label = lt.parse_magnet_uri(item).name or item[:60] + "…"
            else:
                label = os.path.basename(item)
            self.log_event("torrent", t("log_added", label))
            self.toast("success", t("toast_added"), ti.name() if ti is not None else label)
            if not is_magnet and self.cfg.get("delete_torrent_file") and item.lower().endswith(".torrent"):
                try:
                    os.remove(item)
                except OSError:
                    pass
        except Exception as e:
            QMessageBox.warning(self, APP_TITLE, t("add_error", e))
        self.tick()

    def add_torrent_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, t("add_torrent"), "", t("torrent_filter"))
        if files:
            self.add_items(files)

    def queue_items(self, items: list[str]):
        """Explorer opens several selected .torrent files as several launches, each handing its file
        to this copy: gather what arrives within a moment and add it as one batch."""
        if not hasattr(self, "_incoming"):
            self._incoming: list[str] = []
            self._incoming_timer = QTimer(self)
            self._incoming_timer.setSingleShot(True)
            self._incoming_timer.setInterval(700)
            self._incoming_timer.timeout.connect(self._flush_incoming)
        self._incoming += items
        self._incoming_timer.start()

    def _flush_incoming(self):
        items, self._incoming = list(dict.fromkeys(self._incoming)), []
        if items:
            self.add_items(items)

    def batch_add(self, items: list[str]):
        """BitComet's "Batch download": one window for several torrents."""
        from .panels import BatchAddDialog
        used = sorted({r.save_path for r in self.model.rows})
        d = BatchAddDialog(self.cfg, items, set(self.engine.handles), used, self, self.engine)
        self.show_normal()
        if not d.exec():
            return
        common = d.folder()
        added, errors = 0, []
        for e in d.selected():
            it, folder = e["item"], d.folder_for(e)
            try:
                if it.startswith("magnet:"):
                    key = self.engine.add_magnet(it, save_path=folder, paused=d.paused)
                else:
                    exists = d.existing(e)
                    if exists and d.paused:
                        # "later" = stopped; the check still runs now, and the torrent stops after it
                        key = self.engine.add_torrent_file(it, save_path=folder, paused=False)
                        self.engine.stop(key)
                        self.engine.recheck(key)
                    else:
                        key = self.engine.add_torrent_file(it, save_path=folder, paused=d.paused)
                    if exists:
                        # libtorrent hash-checks the files it finds; ask for the result note
                        self.engine.opts.setdefault(key, {})["checking"] = True
                        self.log_event("torrent", t("ba_check_log", e["name"]))
                    if self.cfg.get("delete_torrent_file") and it.lower().endswith(".torrent"):
                        try:
                            os.remove(it)
                        except OSError:
                            pass
                self.engine.apply_rule(key, d.rule_of(e))
                added += 1
                self.log_event("torrent", t("log_added", e["name"]))
            except Exception as ex:
                errors.append(f"{e['name']}: {ex}")
        if added:
            remember_path(self.cfg, common)
            config.save(self.cfg)
        self.tick()
        msg = t("ba_done_later" if d.paused else "ba_done", added, common)
        self.statusBar().showMessage(msg, 8000)
        if errors:
            QMessageBox.warning(self, t("ba_title"), "\n".join(errors[:15]))

    def save_config(self) -> None:
        config.save(self.cfg)

    def rss_dialog(self) -> None:
        rss.RssDialog(self).exec()

    def add_magnet_dialog(self):
        """BitComet-style «Open from address»: links, magnets and info-hashes, several lines."""
        from .dialogs import AddressDialog
        d = AddressDialog(self)
        if d.exec() and d.items:
            self.add_items(d.items)

    def torrent_editor(self, path: str = ""):
        """Ctrl+Shift+T: a .torrent file → the editor (a file dialog first when none is given)."""
        from . import tedit
        if not path:
            last = self.cfg.get("last_open_dir") or os.path.expanduser("~")
            path, _ = QFileDialog.getOpenFileName(self, t("te_title"), last, t("torrent_filter"))
            if not path:
                return
            self.cfg["last_open_dir"] = os.path.dirname(path)
        tedit.editor_dialog(self, path)

    def folder_trackers(self, folder: str = ""):
        """Replace a tracker in every .torrent of a folder (Ctrl+Shift+R)."""
        d = FolderTrackersDialog(self, folder or self.cfg.get("export_dir", "") or self.cfg.get("last_open_dir", ""))
        d.exec()
        d.deleteLater()
        self.tick()

    def edit_torrent_file_selected(self):
        """The .torrent of a torrent in the client, opened in the editor (saved as a new file)."""
        from . import tedit
        keys = self.selected_keys()
        if not keys:
            return
        data = self.engine.torrent_bytes(keys[0])
        if data is None:
            QMessageBox.information(self, APP_TITLE, t("exp_nometa"))
            return
        row = next((r for r in self.model.rows if r.key == keys[0]), None)
        tedit.editor_dialog(self, data=data, suggested=row.name if row else "")

    def create_torrent_dialog(self):
        d = CreateTorrentDialog(self.cfg, self)
        if d.exec() and d.out_path:
            config.save(self.cfg)
            if d.seed.isChecked():
                try:
                    self.engine.add_torrent_file(d.out_path, save_path=os.path.dirname(os.path.abspath(d.src_path)))
                except Exception as e:
                    QMessageBox.warning(self, APP_TITLE, t("add_error", e))

    @staticmethod
    def _mime_items(md) -> list[str]:
        """.torrent files, folders with .torrent files, magnets and http(s) links being dropped."""
        from .panels import items_from_text, torrents_in
        out: list[str] = []
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    out += torrents_in(u.toLocalFile())
                elif u.scheme() in ("magnet", "http", "https"):
                    out.append(u.toString())
        if not out and md.hasText():
            out = items_from_text(md.text())
        return list(dict.fromkeys(out))

    @classmethod
    def drop_ok(cls, md) -> bool:
        """Is this drag worth accepting? Folders are walked only on drop, so they are a "maybe" here."""
        return bool(md.hasUrls() and any(u.isLocalFile() and (os.path.isdir(u.toLocalFile())
                                                              or u.toLocalFile().lower().endswith(".torrent"))
                                         or u.scheme() in ("magnet", "http", "https") for u in md.urls())
                    or (md.hasText() and not md.hasUrls() and cls._mime_items(md)))

    def dragEnterEvent(self, e):
        if self.drop_ok(e.mimeData()):
            e.acceptProposedAction()
            self._show_drop_hint(True)

    def dragLeaveEvent(self, e):
        self._show_drop_hint(False)

    def dropEvent(self, e):
        self._show_drop_hint(False)
        items = self._mime_items(e.mimeData())
        e.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.add_items(items))     # let the drag source finish first

    def paste_items(self):
        from .panels import items_from_text
        md = QGuiApplication.clipboard().mimeData()
        items = self._mime_items(md) if md is not None else []
        if not items:
            items = items_from_text(QGuiApplication.clipboard().text())
        if items:
            self.add_items(items)
        else:
            self.statusBar().showMessage(t("paste_none"), 5000)

    def add_items(self, items: list[str]):
        """Several at once (drop, paste): links are downloaded first; a whole folder asks once."""
        partial = [i for i in items if i.lower().endswith(".!ac")]
        if partial:                           # an unfinished file opened from Explorer: show its torrent
            items = [i for i in items if i not in partial]
            self.reveal_incomplete(partial[0])
            if not items:
                return
        local = [i for i in items if not i.lower().startswith(("http://", "https://"))]
        links = [i for i in items if i.lower().startswith(("http://", "https://"))]
        if len(local) > 1 and self.cfg.get("show_add_dialog", True):
            self.batch_add(local)
            local = []
        files = [i for i in local if not i.startswith("magnet:")]
        if len(files) > 5 and QMessageBox.question(self, APP_TITLE, t("folder_torrents", len(files))) != QMessageBox.Yes:
            local = [i for i in local if i.startswith("magnet:")]
        for i in local:
            self.add_item(i)
        for url in links:
            self.fetch_torrent(url)

    def fetch_torrent(self, url: str):
        from .panels import TorrentFetcher
        f = TorrentFetcher(url, self)
        self._fetchers.append(f)
        self.log_event("torrent", t("dl_started", url))
        self.statusBar().showMessage(t("dl_started", url[:90]), 5000)

        def done(u, path, err):
            if f in self._fetchers:
                self._fetchers.remove(f)
            f.deleteLater()
            if err or not path:
                self.log_event("error", t("dl_failed", u, err))
                QMessageBox.warning(self, APP_TITLE, t("dl_failed", u, err))
                return
            self.add_item(path)
            if not path.startswith("magnet:"):
                try:
                    os.remove(path)
                except OSError:
                    pass
        f.done.connect(done)
        f.start()

    # ── removing / menu ────────────────────────────────────────
    def remove_selected(self, with_files: bool = False):
        keys = self.selected_keys()
        if not keys:
            return
        rows = {r.key: r for r in self.model.rows}
        owe = [rows[k] for k in keys if k in rows and self.engine.hnr_left(k)]
        text = t("remove_text_one") if len(keys) == 1 else t("remove_text_n", len(keys))
        if owe:
            lines = "\n".join(f"• {r.name[:70]} — {self.engine.hnr_left(r.key)}" for r in owe[:8])
            text += "\n\n" + t("hnr_remove_warn", lines)
        # 1.0.54: the names of what is being removed (first 6, then "…and N more")
        shown = [rows[k] for k in keys if k in rows][:6]
        items = [("fa6s.arrow-up" if r.progress >= 1 else "fa6s.arrow-down", r.name or r.key,
                  fmt_size(r.size)) for r in shown]
        rest = len(keys) - len(shown)
        from .swal import Swal
        box = Swal(self, "warning" if owe else "danger", t("remove_title"), text,
                   [(t("remove_btn"), "danger"), (t("cancel"), "")], default=0, cancel=1,
                   checkbox=t("remove_files_trash" if self.cfg.get("delete_to_trash", True) else "remove_files"), items=items,
                   more=t("remove_more", rest) if rest > 0 else "")
        box.check.setChecked(with_files)
        if box.exec() == 0:
            files = box.checked()
            self.engine.drop_export_copies(keys)         # their copies in Settings → Folders → Copies .torrent
            trash = files and bool(self.cfg.get("delete_to_trash", True))
            for k in keys:
                self.engine.remove(k, delete_files=files, to_trash=trash)
            self.tick()
            self.toast("success", t("toast_removed", len(keys)),
                       t("toast_removed_trash") if trash else t("toast_removed_files") if files else t("toast_removed_kept"))

    def _trash_done(self, name: str, moved: int, left: list[str], kept: int) -> None:
        """A removed torrent's files reached the Recycle Bin — or did not: then they are still on the disk."""
        if kept:
            self.log_event("torrent", t("trash_kept", name, kept))
        if left:
            self.log_event("error", t("trash_failed_log", name, "; ".join(left[:5]) + (" …" if len(left) > 5 else "")))
            self.toast("error", t("trash_failed"), t("trash_failed_text", name))
        elif moved:
            self.log_event("torrent", t("trash_ok", name))

    def _queue_btns(self):
        on = bool(self.selected_keys())
        for b in (getattr(self, "q_up", None), getattr(self, "q_down", None)):
            if b is not None:
                b.setEnabled(on)

    def queue_move(self, where: str):
        keys = self.selected_keys()
        if keys:
            self.engine.queue_move(keys, where)
            # sorted by another column the move would be invisible — show the list in "#" order
            hh = self.table.horizontalHeader()
            if hh.sortIndicatorSection() != C_QUEUE or hh.sortIndicatorOrder() != Qt.AscendingOrder:
                self.table.sortByColumn(C_QUEUE, Qt.AscendingOrder)
            self.tick()
            self.table.scrollTo(self.table.selectionModel().currentIndex())

    def open_folder(self):
        for k in self.selected_keys()[:1]:
            row = next((r for r in self.model.rows if r.key == k), None)
            if row:
                QDesktopServices.openUrl(QUrl.fromLocalFile(row.save_path))

    def export_selected(self):
        """Save .torrent: one → a file dialog, several → a folder (each as <name>.torrent)."""
        keys = self.selected_keys()
        if not keys:
            return
        rows = {r.key: r for r in self.model.rows}
        nometa = [k for k in keys if self.engine.torrent_bytes(k) is None]
        keys = [k for k in keys if k not in nometa]
        if not keys:
            QMessageBox.information(self, APP_TITLE, t("exp_nometa"))
            return
        last = self.cfg.get("last_export_dir") or os.path.expanduser("~")
        saved = []
        try:
            if len(keys) == 1:
                from .engine import _safe_name
                name = _safe_name(rows[keys[0]].name if keys[0] in rows else keys[0]) + ".torrent"
                path, _ = QFileDialog.getSaveFileName(self, t("exp_menu"), os.path.join(last, name), t("torrent_filter"))
                if not path:
                    return
                if not path.lower().endswith(".torrent"):
                    path += ".torrent"
                with open(path, "wb") as f:
                    f.write(self.engine.torrent_bytes(keys[0]))
                saved.append(path)
                folder = os.path.dirname(path)
            else:
                folder = QFileDialog.getExistingDirectory(self, t("exp_menu"), last)
                if not folder:
                    return
                saved = [self.engine.export_torrent(k, folder) for k in keys]
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, t("exp_failed", e))
            return
        self.cfg["last_export_dir"] = folder
        config.save(self.cfg)
        msg = t("exp_done", len(saved), folder)
        if nometa:
            msg += "  " + t("exp_skipped", len(nometa))
        self.log_event("torrent", msg)
        self.statusBar().showMessage(msg, 8000)

    def copy_magnet(self):
        import libtorrent as lt
        keys = self.selected_keys()
        if keys:
            self.copy_text(lt.make_magnet_uri(self.engine.handles[keys[0]]), t("toast_copied_magnet"))

    def context_menu(self, pos):
        idx = self.table.indexAt(pos)
        sm = self.table.selectionModel()
        if idx.isValid() and not sm.isRowSelected(idx.row(), QModelIndex()):
            self.table.selectRow(idx.row())           # right-click on an unselected row selects it
        if not self.selected_keys():                  # empty space: actions for all torrents
            if not self.proxy.rowCount():
                return
            m = QMenu(self)
            m.addAction(icon("fa6s.list-check", "primary"), t("select_all") + "\tCtrl+A", self.select_all)
            m.addSeparator()
            m.addAction(icon("fa6s.play", "success"), t("start_all"), lambda: self.start_selected(True))
            m.addAction(icon("fa6s.pause", "warning"), t("pause_all"), lambda: self._each(self.engine.pause, True))
            m.addAction(icon("fa6s.stop", "danger"), t("stop_all"), lambda: self._each(self.engine.stop, True))
            m.addSeparator()
            m.addAction(icon("fa6s.file-circle-question", "primary"), t("fs_title") + "\tF3", self.file_search)
            m.addAction(icon("fa6s.file-excel", "success"), t("xl_menu") + "\tCtrl+Shift+E", self.export_list)
            m.exec(self.table.viewport().mapToGlobal(pos))
            return
        m = QMenu(self)
        n = len(self.selected_keys())
        if n > 1:
            m.addSection(t("n_selected", n))
        sel = set(self.selected_keys())
        missing = [r.key for r in self.model.rows if r.key in sel and r.state == "missing"]
        if missing:
            a = m.addAction(icon("fa6s.location-dot", "danger"), t("loc_menu"), lambda: self.locate_keys(missing))
            f = a.font(); f.setBold(True); a.setFont(f)
            m.addSeparator()
        m.addAction(icon("fa6s.play", "success"), t("start") + "\tCtrl+S", self.start_selected)
        m.addAction(icon("fa6s.pause", "warning"), t("pause") + "\tCtrl+P", lambda: self._each(self.engine.pause))
        m.addAction(icon("fa6s.stop", "danger"), t("stop") + "\tCtrl+Shift+S", lambda: self._each(self.engine.stop))
        a = m.addAction(icon("fa6s.bolt", "orange"), t("force_start") + "\tCtrl+Shift+F",
                        lambda: self._each(self.engine.force_start))
        a.setToolTip(t("force_tip"))
        qm = m.addMenu(icon("fa6s.list-ol", "primary"), t("queue_menu"))
        for where, name in (("top", "fa6s.angles-up"), ("up", "fa6s.angle-up"),
                            ("down", "fa6s.angle-down"), ("bottom", "fa6s.angles-down")):
            qm.addAction(icon(name, "primary"), t("queue_" + where) + {"up": "\tCtrl+Shift+Up", "down": "\tCtrl+Shift+Down",
                                                                "top": "\tCtrl+Shift+Home", "bottom": "\tCtrl+Shift+End"}[where],
                         lambda w=where: self.queue_move(w))
        m.addAction(icon("fa6s.list-check", "primary"), t("select_all") + "\tCtrl+A", self.select_all)
        m.addSeparator()
        m.addAction(icon("fa6s.folder-open"), t("open_folder") + "\tEnter", self.open_folder)
        self._apps_menu(m, [(k, None) for k in self.selected_keys()[:200]])
        m.addAction(icon("fa6s.rotate"), t("recheck") + "\tCtrl+R", self.recheck_selected)
        m.addAction(icon("fa6s.bullhorn"), t("reannounce") + "\tF5", lambda: self._each(self.engine.reannounce))
        m.addAction(icon("fa6s.link"), t("copy_magnet") + "\tCtrl+M", self.copy_magnet)
        m.addAction(icon("fa6s.file-export", "info"), t("exp_menu") + "\tCtrl+E", self.export_selected)
        if n == 1:
            m.addAction(icon("fa6s.file-pen", "info"), t("te_menu"), self.edit_torrent_file_selected)
        m.addAction(icon("fa6s.file-excel", "success"),
                    (t("xl_menu_sel", n) if n > 1 else t("xl_menu")) + "\tCtrl+Shift+E", self.export_list)
        m.addAction(icon("fa6s.sliders"), t("properties") + "\tAlt+Enter", self.properties_dialog)
        m.addSeparator()
        cm = m.addMenu(icon("fa6s.tag"), t("cat_menu"))
        cm.addAction(t("cat_none"), lambda: self.set_category_selected(""))
        for c in self.cfg.get("categories", []):
            cm.addAction(c["name"], lambda n=c["name"]: self.set_category_selected(n))
        cm.addSeparator()
        cm.addAction(icon("fa6s.plus"), t("cat_new"), self.new_category_for_selected)
        m.addAction(icon("fa6s.hashtag", "teal"), t("tags_menu"), self.tags_dialog)
        m.addAction(icon("fa6s.folder-tree"), t("move_to") + "\tCtrl+Shift+M", self.move_selected)
        if not missing:
            m.addAction(icon("fa6s.location-dot"), t("loc_menu"), lambda: self.locate_keys(self.selected_keys()))
        m.addAction(icon("fa6s.server"), t("edit_trackers"), self.edit_trackers)
        m.addAction(icon("fa6s.right-left"), t("replace_trackers"), self.replace_trackers)
        m.addAction(icon("fa6s.folder-tree"), t("ft_title") + "…\tCtrl+Shift+R", lambda: self.folder_trackers())
        m.addAction(icon("fa6s.stethoscope", "info"), t("tt_menu"), lambda: self.test_announce())
        m.addSeparator()
        m.addAction(icon("fa6s.trash-can", "danger"), t("remove") + "\tDelete", self.remove_selected)
        m.addAction(icon("fa6s.dumpster", "danger"), t("kb_remove_files") + "\tShift+Delete",
                    lambda: self.remove_selected(with_files=True))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def start_network_extras(self):
        """GeoIP database and IP filter list load in background threads."""
        import threading
        from .netx import GeoIP, load_ip_filter
        if self.cfg.get("geoip", True):
            if self.geo is None:
                self.geo = GeoIP(config.data_dir(), self.cfg.get("language", "ru"))
            self.geo.start()
        else:
            self.geo = None
        src = self.cfg.get("ip_filter", "").strip()
        if not src:
            if self.engine.ip_filter_rules:
                self.engine.set_ip_filter([])
            return

        def work():
            try:
                self._ipf_result = ("ok", load_ip_filter(src, config.data_dir()))
            except Exception as e:
                self._ipf_result = ("error", str(e))
        threading.Thread(target=work, daemon=True).start()

    def import_dialog(self):
        from .dialogs import ImportDialog
        d = ImportDialog(self.engine, self.cfg, self)
        if d.exec():
            done, skipped = d.run_import()
            config.save(self.cfg)
            self.refresh_category_combo()
            self.log_event("torrent", t("imp_done", done, skipped))
            self.toast("success", t("imp_title"), t("imp_done", done, skipped))
            self.tick()

    # ── notifications ──────────────────────────────────────────
    def notify(self, text: str, key: str, folder: bool, kind: str = "info"):
        """Window in front → toast inside it; otherwise a Windows toast with buttons, or the tray
        balloon if toasts are off or unavailable."""
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            title, _, rest = text.partition("\n")
            self.toast(kind, title, rest, (lambda: self.on_toast(f"show:{key}")) if key else None)
            return
        if self.cfg.get("toasts", True) and self.notifier.available:
            buttons = ([(t("nt_open_folder"), f"open:{key}")] if folder else []) + [(t("nt_show"), f"show:{key}")]
            if self.notifier.show(APP_TITLE, text, buttons):
                return
        if self.tray.isVisible():
            self.tray.showMessage(APP_TITLE, text, app_icon(), 5000)

    def on_toast(self, arg: str):
        action, _, key = arg.partition(":")
        if action == "update":
            self.show_normal()
            self.show_update()
            return
        if action == "open" and key in self.engine.handles:
            row = next((r for r in self.engine.rows() if r.key == key), None)
            if row:
                QDesktopServices.openUrl(QUrl.fromLocalFile(row.save_path))
            return
        self.show_normal()
        if key:
            for i in range(self.proxy.rowCount()):
                if _row_of(self.proxy.index(i, 0)).key == key:
                    self.table.selectRow(i)
                    break

    # ── window / column state ──────────────────────────────────
    def save_ui_state(self):
        from PySide6.QtCore import QByteArray
        def b64(ba: QByteArray) -> str:
            return bytes(ba.toBase64()).decode()
        self.cfg["ui_state"] = {
            "geometry": b64(self.saveGeometry()),
            "header": b64(self._card_saved if self._card_on and self._card_saved is not None
                          else self._clean_table_saved if self._clean_on and self._clean_table_saved is not None
                          else self.table.horizontalHeader().saveState()),
            "clean_header": b64(self.table.horizontalHeader().saveState() if self._clean_on
                                else self._clean_table if self._clean_table is not None else QByteArray()),
            "side_splitter": b64(self.side_split.saveState()),
            "columns": len(COLS),
            "splitter": b64(self.split.saveState()),
            "tab": self.tabs.currentIndex(),
            "files_header": b64(self._hdr_saved.get("files") or self.files_tbl.header().saveState()),
            "trackers_header": b64(self._hdr_saved.get("tr") or self.tr_tbl.header().saveState()),
            "trackers_columns": len(widgets.TrackersView.COLS),
            "hsplit": b64(self.hsplit.saveState()),
        }
        config.save(self.cfg)

    def restore_ui_state(self):
        from PySide6.QtCore import QByteArray
        st = self.cfg.get("ui_state") or {}

        def ba(key):
            v = st.get(key)
            return QByteArray.fromBase64(v.encode()) if v else None
        if ba("geometry") is not None:
            self.restoreGeometry(ba("geometry"))
        if ba("header") is not None and st.get("columns") == len(COLS):   # a new column = start fresh
            self.table.horizontalHeader().restoreState(ba("header"))
            if self.table.horizontalHeader().sortIndicatorSection() < 0:     # saved before "#" order existed
                self.table.sortByColumn(C_QUEUE, Qt.AscendingOrder)
        if ba("clean_header") is not None and st.get("columns") == len(COLS):
            self._clean_table = ba("clean_header")
        if ba("side_splitter") is not None:
            self.side_split.restoreState(ba("side_splitter"))
        if ba("splitter") is not None and self.split.restoreState(ba("splitter")):
            self._split_restored = self.split.orientation()
        if ba("files_header") is not None:
            self.files_tbl.header().restoreState(ba("files_header"))
        if ba("trackers_header") is not None and st.get("trackers_columns") == len(widgets.TrackersView.COLS):
            self.tr_tbl.header().restoreState(ba("trackers_header"))
        if isinstance(st.get("tab"), int):
            self.tabs.setCurrentIndex(st["tab"])
        if ba("hsplit") is not None:
            self.hsplit.restoreState(ba("hsplit"))
        self.set_sidebar(self.cfg.get("sidebar", True))
        self.set_compact(bool(self.cfg.get("compact_list")))
        self._sync_card_mode()
        self.set_details(bool(self.cfg.get("details_panel", True)))
        self._fit_name()

    def columns_menu(self, pos):
        hh = self.table.horizontalHeader()
        m = QMenu(self)
        m.addSection(t("cols_menu"))
        for c in range(len(COLS)):
            if c == C_NAME:
                continue
            a = m.addAction(t(COLS[c]))
            a.setCheckable(True)
            a.setChecked(not hh.isSectionHidden(c))
            a.toggled.connect(lambda on, c=c: hh.setSectionHidden(c, not on))
        m.addSeparator()
        col = hh.logicalIndexAt(pos)
        if col >= 0 and col != C_NAME:
            m.addAction(icon("fa6s.left-right"), t("cols_fit"), lambda: self.table.resizeColumnToContents(col))
        m.addAction(icon("fa6s.arrows-left-right-to-line"), t("cols_fit_all"), lambda: [
            self.table.resizeColumnToContents(c) for c in range(len(COLS)) if c != C_NAME and not hh.isSectionHidden(c)])
        m.addAction(icon("fa6s.rotate-left"), t("cols_reset"), lambda: (
            self._clean_default_columns() if self._clean_on else hh.restoreState(self._default_header), self._fit_name()))
        m.addAction(icon("fa6s.arrow-down-wide-short"), t("cols_unsort"), self._reset_sort)
        m.addSeparator()
        a = m.addAction(icon("fa6s.bars"), t("compact_menu") + "\tCtrl+Shift+L")
        a.setCheckable(True)
        a.setChecked(ProgressDelegate.compact)
        a.toggled.connect(self.set_compact)
        a = m.addAction(icon("fa6s.table-cells"), t("grid_menu") + "\tCtrl+Shift+G")
        a.setCheckable(True)
        a.setChecked(GridTableView.grid)
        a.toggled.connect(self.set_grid)
        m.exec(hh.mapToGlobal(pos))

    def _reset_sort(self):
        """Back to the order torrents were added in."""
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.proxy.sort(-1)
        self.proxy.invalidate()

    def tags_dialog(self):
        from .dialogs import TagsDialog
        keys = self.selected_keys()
        if not keys:
            return
        rows = {r.key: r for r in self.model.rows}
        sets = [set(rows[k].tags) for k in keys if k in rows]
        all_on = set.intersection(*sets) if sets else set()
        some = set.union(*sets) - all_on if sets else set()
        d = TagsDialog(self.engine.all_tags(), all_on, some, self)
        if not d.exec():
            return
        states = d.states()
        for k in keys:
            cur = set(rows[k].tags) if k in rows else set()
            for tag, st in states.items():
                if st == Qt.Checked:
                    cur.add(tag)
                elif st == Qt.Unchecked:
                    cur.discard(tag)
            self.engine.set_tags(k, list(cur))
        self.cfg["tags"] = sorted(states, key=str.lower)
        config.save(self.cfg)
        self.tick()

    def refresh_tag_combo(self):
        tags = self.engine.all_tags()
        if tags == self._tags_shown:
            return
        self._tags_shown = tags
        cur = self.tag_combo.currentData()
        ic = icon("fa6s.hashtag")
        self.tag_combo.blockSignals(True)
        self.tag_combo.clear()
        self.tag_combo.addItem(ic, t("tags_all"), "")
        for tag in tags:
            self.tag_combo.addItem(ic, tag, tag)
        self.tag_combo.addItem(ic, t("tags_none"), NO_TAG)
        self.tag_combo.setCurrentIndex(max(0, self.tag_combo.findData(cur)))
        self.tag_combo.blockSignals(False)
        self.proxy.set_filter(tag=self.tag_combo.currentData() or "")

    def peers_menu(self, pos):
        keys = self.selected_keys()
        if not keys:
            return
        key = keys[0]
        it = self.peers_tbl.itemAt(pos)
        cell = self.peers_tbl.item(it.row(), 0) if it is not None else None
        ip = cell.data(Qt.UserRole) if cell else ""
        m = QMenu(self)
        m.addAction(icon("fa6s.user-plus", "success"), t("peer_add"), lambda: self.add_peer_dialog(key))
        if self.peers_tbl.rowCount():
            m.addAction(icon("fa6s.list"), t("peer_copy_list"), self.copy_peer_list)
        if ip:
            m.addSeparator()
            addr = self.peers_tbl.item(it.row(), 0).text()
            m.addAction(icon("fa6s.magnifying-glass", "primary"), t("pd_menu"), lambda: self.peer_dialog(key, addr))
            m.addAction(icon("fa6s.copy"), t("peer_copy_ip"), lambda: self.copy_text(ip))
            m.addAction(icon("fa6s.ban", "danger"), t("peer_ban", ip),
                        lambda: (self.engine.ban(ip, t("peer_ban_manual")), self.tick(),
                                 self.toast("warning", t("toast_banned"), ip)))
        m.addAction(icon("fa6s.list"), t("bans_list") + f" ({len(self.engine.bans)})", self.bans_dialog)
        m.exec(self.peers_tbl.viewport().mapToGlobal(pos))

    def peer_dialog(self, key: str, addr: str):
        from .panels import PeerDialog
        PeerDialog(self.engine, key, addr, self.geo, self).exec()
        self.tick()

    def _peer_double_click(self, index):
        keys = self.selected_keys()
        cell = self.peers_tbl.item(index.row(), 0)
        if keys and cell is not None:
            self.peer_dialog(keys[0], cell.text())

    def add_peer_dialog(self, key: str):
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getMultiLineText(self, t("peer_add_title"), t("peer_add_text"),
                                                 QGuiApplication.clipboard().text().strip()[:500]
                                                 if ":" in QGuiApplication.clipboard().text()[:500] else "")
        if not ok or not text.strip():
            return
        n = self.engine.add_peer(key, text)
        if n:
            self.log_event("network", t("peer_added", n))
            self.statusBar().showMessage(t("peer_added", n), 8000)
        else:
            QMessageBox.warning(self, t("peer_add_title"), t("peer_add_bad"))

    def copy_peer_list(self):
        """All peers of the shown torrent as tab-separated lines (header included)."""
        tb = self.peers_tbl
        cols = [c for c in range(tb.columnCount()) if c != 4 and not tb.isColumnHidden(c)]
        lines = ["\t".join(tb.horizontalHeaderItem(c).text() for c in cols)]
        for r in range(tb.rowCount()):
            lines.append("\t".join((tb.item(r, c).text() if tb.item(r, c) else "") for c in cols))
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.statusBar().showMessage(t("peer_copy_list") + f": {tb.rowCount()}", 5000)

    def set_category_selected(self, name: str):
        for k in self.selected_keys():
            self.engine.set_category(k, name)
        self.tick()

    def new_category_for_selected(self):
        name, ok = QInputDialog.getText(self, t("set_grp_cats"), t("cat_prompt"))
        name = name.strip()
        if not ok or not name:
            return
        if name not in [c["name"] for c in self.cfg.get("categories", [])]:
            self.cfg.setdefault("categories", []).append({"name": name, "path": ""})
            config.save(self.cfg)
            self.refresh_category_combo()
        self.set_category_selected(name)

    def move_selected(self):
        keys = self.selected_keys()
        if not keys:
            return
        from .panels import MoveDialog
        rows = [r for r in self.model.rows if r.key in keys]
        d = MoveDialog(self.cfg, rows, self)
        if not d.exec() or not d.folder():
            return
        dest = d.folder()
        remember_path(self.cfg, dest)
        config.save(self.cfg)
        for r in rows:
            if r.state == "moving":
                self.log_event("error", t("mv_busy", r.name))
            elif self.engine.move(r.key, dest, keep_existing=d.keep_existing()):
                self.log_event("torrent", t("mv_started", r.name, dest))
        self.tick()

    def trackers_menu(self, pos):
        keys = self.selected_keys()
        if not keys:
            return
        it = self.tr_tbl.itemAt(pos)
        url = ""
        while it is not None:
            v = it.data(0, Qt.UserRole)
            if isinstance(v, str) and "://" in v:
                url = v
                break
            it = it.parent()
        m = QMenu(self)
        a = m.addAction(icon("fa6s.stethoscope", "info"), t("tt_menu"), lambda: self.test_announce(url))
        f = a.font(); f.setBold(True); a.setFont(f)
        m.addAction(icon("fa6s.bullhorn"), t("reannounce") + "\tF5", lambda: self._each(self.engine.reannounce))
        if url:
            m.addAction(icon("fa6s.copy"), t("tt_copy_url"), lambda: QGuiApplication.clipboard().setText(url))
        m.addSeparator()
        m.addAction(icon("fa6s.server"), t("edit_trackers"), self.edit_trackers)
        m.addAction(icon("fa6s.right-left"), t("replace_trackers"), self.replace_trackers)
        m.addAction(icon("fa6s.folder-tree"), t("ft_title") + "…\tCtrl+Shift+R", lambda: self.folder_trackers())
        m.exec(self.tr_tbl.viewport().mapToGlobal(pos))

    def test_announce(self, url: str = ""):
        from .panels import TrackerTestDialog
        keys = self.selected_keys()
        if keys:
            TrackerTestDialog(self.engine, keys[0], url, self).exec()

    def edit_trackers(self):
        from .dialogs import TrackersDialog
        keys = self.selected_keys()
        if not keys:
            return
        row = next((r for r in self.model.rows if r.key == keys[0]), None)
        d = TrackersDialog(row.name if row else keys[0], self.engine.trackers_raw(keys[0]), self)
        if d.exec():
            self.engine.set_trackers(keys[0], d.result_trackers())
            self.tick()

    def replace_trackers(self):
        from .dialogs import ReplaceTrackersDialog
        d = ReplaceTrackersDialog(self.engine, self.selected_keys(), self)
        if d.exec() and d.changes:
            for key, trs in d.changes.items():          # exactly what the preview showed
                self.engine.set_trackers(key, trs)
                self.engine.reannounce(key)
            n = len(d.changes)
            self.log_event("tracker", t("rep_done", n) + f": «{d.find.text()}» → «{d.repl.text()}»")
            QMessageBox.information(self, t("rep_title"), t("rep_done", n))
            self.tick()

    def refresh_category_combo(self):
        cur = self.cat_combo.currentData()
        self.cat_combo.blockSignals(True)
        self.cat_combo.clear()
        tag = icon("fa6s.tag")
        self.cat_combo.addItem(tag, t("cat_all"), "")
        for c in self.cfg.get("categories", []):
            self.cat_combo.addItem(tag, c["name"], c["name"])
        self.cat_combo.addItem(tag, t("cat_none"), NO_CATEGORY)
        self.cat_combo.setCurrentIndex(max(0, self.cat_combo.findData(cur)))
        self.cat_combo.blockSignals(False)
        self.proxy.set_filter(category=self.cat_combo.currentData() or "")

    def properties_dialog(self):
        keys = self.selected_keys()
        if not keys:
            return
        key = keys[0]
        row = next((r for r in self.model.rows if r.key == key), None)
        task0 = self.engine.task_props(key)
        h = self.engine.handles.get(key)
        basic = None
        if h is not None and h.status().has_metadata:
            basic = {"cfg": self.cfg, "ti": self.engine.current_info(key), "prios": list(h.get_file_priorities()), "progress": {f[0]: f[3] for f in task0["files"]},
                     "meta": {"publisher": task0.get("publisher", ""), "publisher-url": task0.get("publisher_url", "")}}
        d = PropertiesDialog(row.name if row else key, self.engine.props(key), self,
                             task=task0, save_path=row.save_path if row else "", basic=basic)
        if d.exec():
            p = d.result_props()
            task = d.result_task()
            files = d.result_files()
            if files:
                self.engine.apply_files(key, files)
            for k in keys:                       # same settings for every selected torrent
                self.engine.set_props(k, p)
                if k == key:                     # trackers, web seeds and file order belong to this one
                    self.engine.set_task_props(k, task)
                else:
                    self.engine.set_task_props(k, {x: task[x] for x in ("dht", "pex", "lsd") if x in task})

    def settings_dialog(self, page: str = ""):
        while True:
            d = SettingsDialog(self.cfg, self, on_apply=self._apply_settings)
            if page:
                d.open_page(page)
            if d.exec():
                self._apply_settings(d.result_cfg())
            if not d.reset_requested:
                return
            page = d.current_page()                 # "Reset": same page, saved values

    def _apply_settings(self, new_cfg: dict):
        if True:
            old_theme = (self.cfg.get("theme"), self.cfg.get("ui_style"), self.cfg.get("mica"))
            old_net = (self.cfg.get("ip_filter"), self.cfg.get("geoip"))
            old_lang = self.cfg.get("language", "ru")
            old_export = self.cfg.get("export_dir", "")
            self.cfg.update(new_cfg)
            config.save(self.cfg)
            self.toast("success", t("toast_settings"))
            ProgressDelegate.style = self.cfg.get("progress_style", "classic")
            self.piece_map.grid.style = self.cfg.get("piecemap_style", "grid")
            self.piece_map.grid._fit(); self.piece_map.grid.update()
            TorrentModel.name_icon = self.cfg.get("name_icon", "state")
            if Kpi.mode != self.cfg.get("kpi_mode", "line"):
                Kpi.mode = self.cfg.get("kpi_mode", "line")
                self.retheme()
            self.set_compact(bool(self.cfg.get("compact_list")))
            GridTableView.grid = bool(self.cfg.get("list_grid"))
            self.table.viewport().update()
            self.engine.apply_settings(self.cfg)
            self.set_mini(bool(self.cfg.get("mini_widget")))
            self._sched_state = None             # re-apply schedule limits on next tick
            self._update_alt_ui()
            self.refresh_category_combo()
            if (self.cfg.get("ip_filter"), self.cfg.get("geoip")) != old_net:
                self.start_network_extras()
            if (self.cfg.get("theme"), self.cfg.get("ui_style"), self.cfg.get("mica")) != old_theme:
                theme.apply(QApplication.instance(), self.cfg["theme"], self.cfg.get("ui_style", "soft"),
                            mica=bool(self.cfg.get("mica", True)) and winint.mica_supported())
                self.retheme()
            if self.cfg.get("language", "ru") != old_lang:
                self._mark_lang()
                QTimer.singleShot(0, self.ask_restart)      # after the settings window has closed
            new_export = self.cfg.get("export_dir", "")
            if new_export and new_export != old_export and self.engine.handles:
                # the copies folder only gets torrents added from now on — offer the ones already here
                QTimer.singleShot(0, lambda f=new_export: self._export_existing(f))

    def _export_existing(self, folder: str) -> None:
        keys = list(self.engine.handles)
        if QMessageBox.question(self, APP_TITLE, t("exp_existing_q", len(keys), folder)) != QMessageBox.Yes:
            return
        saved = failed = 0
        for k in keys:
            try:
                self.engine.export_torrent(k, folder)      # the same file already there is kept, not doubled
                saved += 1
            except Exception:
                failed += 1                                # a magnet without metadata yet
        self.toast("success", t("exp_existing_done", saved, folder) + (f" · {t('exp_existing_skip', failed)}"
                                                                         if failed else ""))

    # ── refresh ────────────────────────────────────────────────
    def tick(self):
        self._ticks = getattr(self, "_ticks", 0) + 1
        if self._ticks % 600 == 0:
            self._maybe_check_updates()
        if self._ticks % 5 == 0:                 # watch folder + VPN binding every 5 s
            self.engine.scan_watch_dir()
            ok = self.engine.check_binding()
            if ok is not None and self.tray.isVisible():
                bind = self.cfg.get("bind_interface", "")
                self.tray.showMessage(APP_TITLE, t("meta_vpn_ok" if ok else "meta_vpn_down", bind), app_icon(), 5000)
        if self._update_result is not None:
            self._handle_update_result()
        if self._port_result is not None:
            self._handle_port_result()
        if self._ipf_result is not None:
            kind, val = self._ipf_result
            self._ipf_result = None
            if kind == "ok":
                self.engine.set_ip_filter(val)
                self.log_event("network", t("ipf_loaded", len(val)))
            else:
                self.log_event("error", t("ipf_error", val))
        self.engine.poll()
        rows = self.engine.rows()
        self.model.update(rows)
        self._sync_empty(bool(rows))
        if self._red_on:
            self._red_regroup()
            self._red_now_update()

        for key, b in self.pills.items():
            n = sum(1 for r in rows if state_ok(r, key))
            b.setText(f"{t('f_' + key)}  {n}")

        hosts = sorted({r.tracker_host for r in rows})
        have = [self.tracker_combo.itemData(i) for i in range(1, self.tracker_combo.count())]
        if hosts != have:
            cur = self.tracker_combo.currentData()
            self.tracker_combo.blockSignals(True)
            while self.tracker_combo.count() > 1:
                self.tracker_combo.removeItem(1)
            srv = icon("fa6s.server")
            for h in hosts:
                self.tracker_combo.addItem(srv, h, h)
            self.tracker_combo.setCurrentIndex(max(0, self.tracker_combo.findData(cur)))
            self.tracker_combo.blockSignals(False)
            self.proxy.set_filter(tracker=self.tracker_combo.currentData() or "")

        while self.engine.trashed:
            self._trash_done(*self.engine.trashed.pop(0))
        while self.engine.messages:
            self.log_event(*self.engine.messages.pop(0))
        while self.engine.finished_names:
            name, key = self.engine.finished_names.pop(0)
            self.log_event("torrent", t("finished_note", name))
            self.notify(t("finished_note", name), key, folder=True, kind="success")
            self._run_done_action(key)

        bad = {r.key for r in rows if r.state == "tracker_error"}
        for r in rows:
            if r.key in bad and r.key not in self._tr_bad:
                self.notify(f"{t('toast_tr_error')}: {r.name}\n{r.error}", r.key, folder=False, kind="error")
        self._tr_bad = bad

        # 1.0.55: the torrent itself stopped on an error (file in use, no access, disk gone…)
        io_bad = {r.key for r in rows if r.state == "error"}
        for r in rows:
            if r.key in io_bad and r.key not in self._io_bad:
                self.log_event("error", t("toast_io_error_log", r.name, r.error or "?"))
                self.notify(f"{t('toast_io_error')}: {r.name}\n{r.error or ''}".rstrip(), r.key,
                            folder=True, kind="error")
        self._io_bad = io_bad

        self.refresh_tag_combo()
        if self.sidebar.isVisible():
            self._refresh_sidebar(rows)
            if self.proxy.sidebar is not None:
                self.proxy.invalidateFilter()      # counts / states moved: re-apply the live filters
        while self.engine.cross_results:
            name, key, prog = self.engine.cross_results.pop(0)
            msg = t("cross_ok", name) if prog >= 1.0 else t("cross_partial", name, f"{prog:.1%}")
            self.log_event("torrent" if prog >= 1.0 else "error", msg)
            self.notify(msg, key, folder=False)

        while self.engine.moved_names:
            name, key, err = self.engine.moved_names.pop(0)
            if err:
                self.log_event("error", t("mv_failed", name, err))
                self.notify(t("mv_failed", name, err), key, folder=False, kind="error")
            else:
                self.log_event("torrent", t("mv_done", name))
                self.notify(t("mv_done", name), key, folder=True, kind="success")
        while self.engine.checked_names:
            name, key, prog = self.engine.checked_names.pop(0)
            msg = t("rc_done", name, f"{prog:.1%}".replace(".0%", "%"))
            self.log_event("torrent" if prog >= 1 else "error", msg)
            self.notify(msg, key, folder=False)
        if self.engine.missing_names:
            found = list(self.engine.missing_names)
            self.engine.missing_names.clear()
            for name, key, folder in found:
                self.log_event("error", t("miss_found", name, folder).replace("\n", " "))
            if len(found) == 1:
                self.notify(t("miss_found", *found[0][::2]), found[0][1], folder=False)
            else:
                self.notify(t("miss_many", len(found)), "", folder=False)

        while self.engine.partial_names:            # 1.0.55: some files of a complete torrent deleted
            name, key, n, total, first = self.engine.partial_names.pop(0)
            self.log_event("error", t("part_log", name, n, total, first))
            self.notify(t("part_note", name, n, total, first), key, folder=True, kind="error")

        while self.engine.stopped_names:
            name, key = self.engine.stopped_names.pop(0)
            self.log_event("torrent", t("stopped_note", name))
            self.notify(t("stopped_note", name), key, folder=False)

        sched = self.apply_schedule()

        st = self.engine.ses.status()
        down, up = st.payload_download_rate, st.payload_upload_rate
        self.g_hist[0].append(down)
        self.g_hist[1].append(up)
        live = set()
        for r in rows:
            hd, hu = self.t_hist.setdefault(r.key, (deque(maxlen=3600), deque(maxlen=3600)))
            hd.append(r.down_rate)
            hu.append(r.up_rate)
            live.add(r.key)
        for k in [k for k in self.t_hist if k not in live]:
            del self.t_hist[k]
        self._tick_extras(rows, down, up)
        active = sum(1 for r in rows if r.state in ("downloading", "seeding", "metadata", "checking", "tracker_error"))
        # site style: lines under the values — speed vs. this session's peak, active share, session ratio
        self._kpi_peak = (max(getattr(self, "_kpi_peak", (1, 1))[0], down, 1),
                          max(getattr(self, "_kpi_peak", (1, 1))[1], up, 1))
        s_up = st.total_payload_upload - self._session_up0
        s_down = max(1, st.total_payload_download - getattr(self, "_session_down0", 0))
        self.k_down.set(fmt_size(down) + "/s", t("kpi_down"), down / self._kpi_peak[0])
        self.k_up.set(fmt_size(up) + "/s", t("kpi_up"), up / self._kpi_peak[1])
        self.k_active.set(str(active), t("kpi_active", len(rows)), active / max(1, len(rows)))
        self.k_session.set(fmt_size(s_up), t("kpi_session"), s_up / s_down)
        self._tick_statusbar(st, down, up)

        dht = t("meta_dht", st.dht_nodes) if self.cfg.get("dht") else t("meta_dht_off")
        dot = f'<span style="color:{C["border"]}">&nbsp;•&nbsp;</span>'
        parts = [t("subtitle"), t("meta_version", VERSION), t("meta_port", self.engine.ses.listen_port()), dht]
        if config.is_portable():
            parts.insert(2, t("meta_portable"))
        base = len(parts)                        # everything after it is a notice, not a fact
        if self.engine.bans:
            parts.append(f'<a href="bans" style="color:{C.get("head_link", C["secondary"])};text-decoration:none">'
                         f'{t("meta_bans", len(self.engine.bans))}</a>')
        if self.cfg.get("alt_on"):
            parts.append(f'<span style="color:{C.get("head_ok", C["success"])}">&#128034; {t("meta_alt")}</span>')
        elif sched:
            parts.append(f'<span style="color:{C["warning_text"]}">&#9200; {t("meta_sched")}</span>')
        bind = self.cfg.get("bind_interface", "")
        if bind:
            if self.engine.bind_ok:
                parts.append(f'<span style="color:{C["success_text"] if theme.current_name == "dark" else C["success"]}">'
                             f'&#128274; {t("meta_vpn_ok", bind)}</span>')
            else:
                parts.append(f'<span style="color:{C["danger"]}">&#9888; {t("meta_vpn_down", bind)}</span>')
        self.meta.setText(dot.join(parts))
        if self._clean_on:
            self.sb_note.setText(dot.join(parts[len(parts) - extra:] if (extra := len(parts) - base) else []))
            self.speed_strip.show_speed(self.g_hist, down, up)
        self.tray.setToolTip(f"{APP_TITLE}\n↓ {fmt_size(down)}/s  ↑ {fmt_size(up)}/s")
        self.refresh_details()

    def refresh_details(self):
        cur = self.tabs.currentWidget()
        if cur is self.stats_view:          # global, works without a selected torrent
            self.stats_view.refresh(self)
        keys = self.selected_keys()
        row = next((r for r in self.model.rows if keys and r.key == keys[0]), None)
        if cur is self.graph_page:
            hist = self.t_hist.get(row.key) if row else None
            self.graph.set_series(*(hist or self.g_hist))
            self.graph_title.setText(row.name if row and hist else t("gr_all"))
        if row is None:
            for lab in self.g.values():
                lab.setText("—")
            self.sum_speed.setText("" if self._clean_on else "—")
            if self._clean_on:
                self.g["gen_name"].setText(t("cl_pick"))
                self.sum_graph.set_series(deque(), deque())
            self.sum_states.set_states([], False)
            self.sum_avail.set_avail([])
            self.sum_have.setText("")
            self.sum_copies.setText("")
            self.peers_tbl.setRowCount(0)
            self.peers_summary.hide()
            self.tr_tbl.clear_view()
            self.files_tbl.clear()
            self.files_tbl.key = None
            self.task_log.show_log(None, [])
            self.piece_map.show_map({}, False)
            return

        if cur is self.summary_page or cur is self.details_page:
            self._refresh_summary(row)
        elif cur is self.files_tbl:
            self.refresh_files(row.key)
        elif cur is self.tr_tbl:
            self.tr_tbl.update_trackers(row.key, self.engine.trackers(row.key), self.engine.peer_sources(row.key))
            if getattr(self, "_tr_detail_on", False) and not getattr(self.tr_tbl, "_opened", None) == row.key:
                self.tr_tbl.expandAll()                 # a new torrent: open every tracker's announces
                self.tr_tbl._opened = row.key
        elif cur is self.peers_page:
            self._refresh_peers(row)
        elif cur is self.task_log:
            self.task_log.show_log(row.key, self.engine.task_log(row.key), self.engine.task_log_seq(row.key))
        elif cur is self.piece_map:
            self.piece_map.show_map(self.engine.piece_map(row.key), row.progress >= 1.0)

    def _refresh_summary(self, row):
        inf = self.engine.info(row.key)
        trs = self.engine.trackers(row.key)
        pm = self.engine.piece_map(row.key)
        hist = self.t_hist.get(row.key)
        if hist:
            self.sum_graph.set_series(*hist)
        self.sum_speed.setText(self._speed_html(fmt_size(row.down_rate), fmt_size(row.up_rate)) if self._clean_on else
                               f"↓ {fmt_size(row.down_rate)}/s   ↑ {fmt_size(row.up_rate)}/s")
        states = pm.get("states", [])
        self.sum_states.set_states(states, row.progress >= 1.0)
        self.sum_avail.set_avail(pm.get("avail", []))
        self.sum_have.setText(f"{row.progress * 100:.1f}%" if states else "")
        self.sum_copies.setText(t("gen_copies", f"{details.copies(pm['avail']):.2f}") if states else "")

        def when(ts):
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts and ts > 0 else "—"

        def dur(sec):
            h, m = divmod(sec // 60, 60)
            return f"{h}:{m:02d}:{sec % 60:02d}"

        active = inf.get("active", 0)
        dl_lim, ul_lim = self.engine.limits(row.key)
        avg_dl = row.downloaded / active if active else 0
        avg_ul = row.uploaded / active if active else 0
        left = max(0, row.size - int(row.size * row.progress))
        vals = {
            "gen_active": t("gen_active_val", dur(active), dur(inf.get("seeding", 0))),
            "gen_eta": fmt_eta(row.eta) if row.eta >= 0 and row.progress < 1 else "—",
            "gen_downloaded": fmt_size(row.downloaded),
            "gen_uploaded": fmt_size(row.uploaded),
            "gen_dl_speed": t("gen_avg", fmt_size(row.down_rate) + "/s", fmt_size(avg_dl) + "/s"),
            "gen_ul_speed": t("gen_avg", fmt_size(row.up_rate) + "/s", fmt_size(avg_ul) + "/s"),
            "gen_dl_limit": fmt_size(dl_lim) + "/s" if dl_lim else t("unlimited"),
            "gen_ul_limit": fmt_size(ul_lim) + "/s" if ul_lim else t("unlimited"),
            "gen_ratio": fmt_ratio(row.ratio),
            "gen_conn": t("gen_conn_val", row.seeds, row.peers),
            "gen_name": row.name,
            "gen_path": row.save_path,
            "gen_size": f"{fmt_size(row.size)} ({row.size:,} B)".replace(",", " "),
            "gen_left": fmt_size(left) if row.progress < 1 else "0",
            "gen_tracker": trs[0]["url"] if trs else "DHT",
            "gen_error": row.error or "—",
            "gen_added": when(inf.get("added")),
            "gen_completed": when(inf.get("completed")),
            "gen_private": "—" if inf.get("private") is None else t("yes" if inf["private"] else "no"),
            "gen_creator": inf.get("creator") or "—",
            "gen_hash1": inf.get("v1") or "—",
            "gen_hash2": inf.get("v2") or "—",
            "gen_piece_info": (f"{pm['have']} / {pm['total']} × {fmt_size(inf['piece_len'])}"
                               if pm and inf.get("piece_len") else "—"),
            "gen_files": str(inf.get("files") or "—"),
            "gen_created": when(inf.get("created")),
            "gen_comment": inf.get("comment") or "—",
            "gen_hnr": row.hnr or ("✓" if self.engine.tracker_rule(row.tracker_host) else "—"),
            "gen_tags": ", ".join(row.tags) or "—",
            "gen_cat": row.category or "—",
            "gen_seed_limits": self._seed_limits_text(row.key),
        }
        for k, v in vals.items():
            lab = self.g[k]
            if lab.text() != v:
                lab.setText(v)
                lab.setToolTip(v if len(v) > 30 else "")
        if self._clean_on:                     # a narrow column: no bytes, the current speeds are on top already
            self.g["gen_size"].setText(fmt_size(row.size))
            self.g["gen_dl_speed"].setText(fmt_size(avg_dl) + "/s")
            self.g["gen_ul_speed"].setText(fmt_size(avg_ul) + "/s")
        self.g["gen_error"].setStyleSheet(f"color:{C['danger']};" if row.error else "")

    def _seed_limits_text(self, key: str) -> str:
        """Per-torrent stop-seeding rule: the global one / switched off / its own ratio and hours."""
        try:
            p = self.engine.props(key)
        except KeyError:
            return "—"
        if p["stop_mode"] == "never":
            return t("seed_lim_off")
        if p["stop_mode"] == "custom":
            parts = []
            if p["stop_ratio"]:
                parts.append(t("seed_lim_ratio", f"{p['stop_ratio']:g}"))
            if p["stop_hours"]:
                parts.append(t("seed_lim_hours", p["stop_hours"]))
            return " · ".join(parts) or t("seed_lim_off")
        return t("seed_lim_global")

    def _refresh_peers(self, row):
        peers = self.engine.peers(row.key)
        by_country: dict[str, list] = {}
        geo = {}
        for p in peers:
            code, cname = self.geo.lookup(p["host"]) if self.geo else ("", "")
            geo[p["host"]] = (code, cname)
            ent = by_country.setdefault(code, [cname, 0])
            ent[1] += 1
        self.peers_summary.setText(_country_strip(by_country, len(peers)))
        self.peers_summary.setVisible(bool(peers))
        self.peers_tbl.setSortingEnabled(False)
        self.peers_tbl.setRowCount(len(peers))
        for i, p in enumerate(peers):
            code, cname = geo[p["host"]]
            vals = (p["ip"], cname or code, p["client"], f"{p['progress'] * 100:.1f}%", "",
                    t("src_" + p["source"]), fmt_speed(p["down"]), fmt_speed(p["up"]),
                    fmt_size(p["downloaded"]) if p["downloaded"] else "0",
                    fmt_size(p["uploaded"]) if p["uploaded"] else "0",
                    fmt_speed(p["peer_rate"]), t("init_local" if p["local"] else "init_remote"),
                    "uTP" if p["utp"] else "TCP", "✓" if p["encrypted"] else "—", fmt_eta(p["connected"]))
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j == 0:
                    it.setData(Qt.UserRole, p["host"])
                    it.setIcon(widgets.icon("fa6s.seedling" if p["seed"] else "fa6s.circle-user",
                                            "success" if p["seed"] else "primary"))
                elif j == 1 and code:
                    it.setIcon(widgets.flag_icon(code) or widgets.icon("fa6s.earth-europe", "info"))
                    it.setToolTip(f"{code} — {cname}")
                elif j == 4:
                    it.setData(details.PeerPiecesDelegate.ROLE, p["pieces"])
                elif j == 13 and p["encrypted"]:
                    it.setIcon(widgets.icon("fa6s.lock", "success"))
                    it.setText("")
                    it.setToolTip(t("peer_enc"))
                if j in (3, 6, 7, 8, 9, 10):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.peers_tbl.setItem(i, j, it)

    # ── speed schedule ─────────────────────────────────────────
    def schedule_active(self) -> bool:
        cfg = self.cfg
        if not cfg.get("sched_enabled"):
            return False
        now = datetime.now().strftime("%H:%M")
        a, b = cfg.get("sched_from", "08:00"), cfg.get("sched_to", "23:00")
        return (a <= now < b) if a <= b else (now >= a or now < b)   # window may cross midnight

    def effective_limits(self) -> tuple[int, int]:
        """Global limits in force now (KiB/s): turtle > schedule > normal."""
        cfg = self.cfg
        if cfg.get("alt_on"):
            return int(cfg.get("alt_dl", 0)), int(cfg.get("alt_ul", 0))
        if self._sched_state:
            return int(cfg.get("sched_dl", 0)), int(cfg.get("sched_ul", 0))
        return int(cfg.get("dl_limit", 0)), int(cfg.get("ul_limit", 0))

    def apply_schedule(self) -> bool:
        """Switch between normal, scheduled and alternative global limits; True inside the schedule window."""
        active = self.schedule_active()
        alt = bool(self.cfg.get("alt_on"))
        if active != self._sched_state or alt != self._alt_state:
            if active != self._sched_state and (self._sched_state is not None or active):
                self.log_event("system", t("sch_on" if active else "sch_off"))
            self._sched_state = active
            self._alt_state = alt
            self.engine.set_global_limits(*self.effective_limits())
        return active

    def set_alt(self, on: bool):
        """«Turtle»: the alternative limits on / off (status bar, tray, mini window, Ctrl+T)."""
        on = bool(on)
        if bool(self.cfg.get("alt_on")) != on:
            self.cfg["alt_on"] = on
            config.save(self.cfg)
            dl, ul = self.effective_limits() if on else (0, 0)
            self.log_event("system", t("alt_log_on", self._lim_text(dl), self._lim_text(ul)) if on else t("alt_log_off"))
        self.apply_schedule()
        self._update_alt_ui()
        if self.mini is not None:
            self.mini.update()

    @staticmethod
    def _lim_text(kib: int) -> str:
        return fmt_size(kib * 1024).replace(".00", "") + "/s" if kib else "∞"

    def _update_alt_ui(self):
        on = bool(self.cfg.get("alt_on"))
        b = getattr(self, "sb_alt", None)
        if b is None:
            return
        dl, ul = int(self.cfg.get("alt_dl", 0)), int(self.cfg.get("alt_ul", 0))
        b.setIcon(icon("mdi6.tortoise", "success" if on else "secondary"))
        b.setText(f"↓ {self._lim_text(dl)}  ↑ {self._lim_text(ul)}" if on else "")
        b.setToolTip(t("sb_alt_tip_on" if on else "sb_alt_tip_off", self._lim_text(dl), self._lim_text(ul)))

    # ── files tab ──────────────────────────────────────────────
    PRIO_TEXT = {PRIO_SKIP: "prio_skip", PRIO_NORMAL: "prio_normal", PRIO_HIGH: "prio_high"}

    def refresh_files(self, key: str):
        self.files_tbl.update_files(key, self.engine.files(key))
        if self._card_on:
            self._files_apply_chips()

    def files_menu(self, pos):
        key = self.files_tbl.key
        idxs = self.files_tbl.selected_indices()
        if not key or not idxs:
            return
        m = QMenu(self)
        if len(idxs) == 1:
            if self.can_view_file(key, idxs[0]):
                m.addAction(icon("fa6s.eye", "primary"), t("vw_open"), lambda: self.view_file(key, idxs[0]))
            m.addAction(icon("fa6s.file-arrow-up", "primary"), t("file_open"), lambda: self.open_file(key, idxs[0]))
        m.addAction(icon("fa6s.folder-open", "warning"), t("file_show"), lambda: self.show_file(key, idxs[0]))
        self._apps_menu(m, [(key, list(idxs))])
        m.addSeparator()
        if len(idxs) > 1:
            m.addSection(t("file_prio_n", len(idxs)))
        for prio, name, col in ((PRIO_HIGH, "fa6s.angles-up", "primary"),
                                (PRIO_NORMAL, "fa6s.minus", "secondary"),
                                (PRIO_SKIP, "fa6s.ban", "danger")):
            m.addAction(icon(name, col), t(self.PRIO_TEXT[prio]),
                        lambda p=prio: (self.engine.set_file_priority(key, idxs, p), self.refresh_files(key)))
        m.addSeparator()
        m.addAction(icon("fa6s.folder-open", "warning"), t("open_folder"), self.open_folder)
        m.exec(self.files_tbl.viewport().mapToGlobal(pos))

    # ── ArtCore Player / Music / Convert (1.0.54) ─────────────────
    def _apps_menu(self, m: QMenu, targets: list[tuple[str, list[int] | None]]):
        """Adds "Open in ArtCore Player / Music" and "Convert in ArtCore Convert" for the finished
        video / audio files of the targets [(torrent key, file indices or None = all)]."""
        from . import apps
        video: list[str] = []
        audio: list[str] = []
        for key, idxs in targets:
            try:
                got = apps.ready_media(self.engine, key, idxs)
            except Exception:
                continue
            video += got["video"]
            audio += got["audio"]
        if not video and not audio:
            return
        sub = m.addMenu(icon("fa6s.photo-film", "primary"), t("app_menu"))
        jobs = []
        if video:
            jobs.append(("player", "fa6s.circle-play", "primary", t("app_play"), video))
        if audio:
            jobs.append(("music", "fa6s.music", "purple", t("app_music"),
                         [p for p in audio if os.path.splitext(p)[1].lower() not in apps.PLAYLIST_EXT]
                         or audio))
        conv = [p for p in video + audio if os.path.splitext(p)[1].lower() not in apps.PLAYLIST_EXT]
        if conv:
            jobs.append(("convert", "fa6s.film", "orange", t("app_convert"), conv))
        for app, ic, col, label, files in jobs:
            if apps.find(app):
                text = label + (f"  ({t('app_n_files', len(files))})" if len(files) > 1 else "")
                sub.addAction(icon(ic, col), text, lambda a=app, f=files: self.send_to_app(a, f))
            else:
                url = apps.releases_url(app)
                sub.addAction(icon(ic, "secondary"), t("app_missing", apps.title(app)),
                              lambda u=url: QDesktopServices.openUrl(QUrl(u)))

    def send_to_app(self, app: str, files: list[str]) -> bool:
        from . import apps
        if not files:
            return False
        # Windows' command line holds ~32 000 characters — very large packs go in part
        out, length = [], 0
        for f in files:
            length += len(f) + 3
            if length > 30000:
                break
            out.append(f)
        err = apps.launch(app, out)
        what = os.path.basename(out[0]) if len(out) == 1 else t("app_n_files", len(out))
        if err:
            self.log_event("error", t("app_fail", apps.title(app), err))
            self.toast("error", apps.title(app), t("app_fail", apps.title(app), err))
            return False
        self.log_event("system", t("app_sent", apps.title(app), what))
        return True

    def open_file(self, key: str, idx: int):
        path = self.engine.abs_file_path(key, idx)
        if path and os.path.isfile(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
            self.show_file(key, idx)

    def show_file(self, key: str, idx: int):
        """Explorer with the file selected; its folder if the file isn't there yet."""
        path = self.engine.abs_file_path(key, idx)
        if not path:
            return
        if os.name == "nt" and os.path.exists(path):
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            return
        folder = os.path.dirname(path)
        while folder and not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # ── window / quit ──────────────────────────────────────────
    def show_normal(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if not self._quitting and self.cfg.get("minimize_to_tray") and QSystemTrayIcon.isSystemTrayAvailable():
            e.ignore()
            self.hide()
            return
        if not self._quitting and not self._session_ending and not self._confirm_quit():
            e.ignore()
            return
        self.quit()
        e.accept()

    def toast(self, kind: str, title: str, text: str = "", on_click=None):
        """In-window notification (when the window is hidden it goes to Windows instead)."""
        if not self.isVisible() or self.isMinimized():
            return
        self.toasts.show(kind, title, text, on_click)

    def copy_text(self, text: str, what: str = ""):
        QGuiApplication.clipboard().setText(text)
        self.toast("info", t("toast_copied"), what or (text if len(text) < 80 else text[:77] + "…"))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "toasts"):
            self.toasts.layout()

    def showEvent(self, e):
        super().showEvent(e)
        self._place_details()
        self._fit_toolbar()                      # the real font sizes are known only now
        QTimer.singleShot(0, self._place_material_overlays)   # and so is which floating buttons are visible

    def request_quit(self):
        """Quit asked for by the user (button, tray, Ctrl+Q): confirm first unless turned off."""
        if self._confirm_quit():
            self.quit()

    def _confirm_quit(self) -> bool:
        if not self.cfg.get("confirm_quit", True) or self._session_ending:
            return True
        rows = self.model.rows
        dl = sum(1 for r in rows if r.state in ("downloading", "metadata")
                 or (r.state == "tracker_error" and r.progress < 1))
        seed = sum(1 for r in rows if r.state == "seeding" or (r.state == "tracker_error" and r.progress >= 1))
        from .swal import ask
        ok, dont_ask = ask(self if self.isVisible() else None, "quit", t("quit_q"),
                           t("quit_active", dl, seed) if dl or seed else "",
                           ok=t("quit"), ok_style="danger", checkbox=t("quit_dont_ask"))
        if not ok:
            return False
        if dont_ask:
            self.cfg["confirm_quit"] = False
            config.save(self.cfg)
        return True

    def _on_session_end(self, *_):
        """Windows is logging off / shutting down: no questions, just save and go."""
        self._session_ending = True
        self.quit()

    def quit(self, installer: str = "", restart: bool = False):
        if self._quitting:
            return
        self._quitting = True
        try:
            self.save_ui_state()
        except Exception:
            pass
        self.timer.stop()
        self.tray.hide()
        if self.mini is not None:
            self.mini.hide()
        winint.keep_awake(False)
        self.engine.shutdown()
        if installer:                            # self-update: session saved, let the installer in
            from . import updater
            winint.release_mutex()
            updater.run_installer(installer)
        elif restart:
            self._relaunch()
        QApplication.quit()

    def _relaunch(self):
        """Start a new copy (it waits until this one is gone) — used after a language switch."""
        import subprocess
        import sys
        srv = getattr(self, "server", None)
        if srv is not None:
            srv.close()
        winint.release_mutex()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")]
        cmd.append("--restarted")
        flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        try:
            subprocess.Popen(cmd, close_fds=True, creationflags=flags, cwd=os.path.dirname(cmd[-2]) if len(cmd) > 2 else None)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, str(e))
