"""The "Files without a torrent" window (1.0.66): what leftovers.scan() found, ticked ones go to the Recycle Bin."""
from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

from . import leftovers, theme, trash
from .i18n import t


class _Scan(QThread):
    done = Signal(object)
    at = Signal(str)

    def __init__(self, engine, folders, parent=None):
        super().__init__(parent)
        self.engine, self.folders, self.stop = engine, folders, False

    def run(self):
        last = [0.0]

        def tell(p):
            if time.monotonic() - last[0] > 0.1:
                last[0] = time.monotonic()
                self.at.emit(p)
        try:
            res = leftovers.scan(self.folders, self.engine.used_paths(), lambda: self.stop, tell)
        except Exception as e:                      # shown in the window
            res = e
        self.done.emit(res)


class _Recycle(QThread):
    done = Signal(object, object, object)           # recycled, used by a torrent again, left on the disk
    at = Signal(int)

    def __init__(self, engine, paths, parent=None):
        super().__init__(parent)
        self.engine, self.paths = engine, paths

    def run(self):
        ok, busy, left = [], [], []
        for i, p in enumerate(self.paths):
            try:
                if not leftovers.still_free(p, self.engine.used_paths()):
                    busy.append(p)
                elif trash.send([p], wait=1.0):
                    left.append(p)
                else:
                    ok.append(p)
            except Exception:
                left.append(p)
            self.at.emit(i + 1)
        self.done.emit(ok, busy, left)


class _Row(QTreeWidgetItem):
    def __lt__(self, other):
        c = self.treeWidget().sortColumn()
        a, b = self.data(c, Qt.UserRole), other.data(c, Qt.UserRole)
        return a < b if a is not None and b is not None else self.text(c).lower() < other.text(c).lower()


class LeftoversDialog(QDialog):
    def __init__(self, engine, cfg: dict, parent=None):
        super().__init__(parent)
        from .ui import _blue_banner, _theme_title_bar, icon
        _theme_title_bar(self)
        self.engine, self.cfg, self.icon = engine, cfg, icon
        self.job = None
        self.setWindowTitle(t("lo_title"))
        self.resize(1020, 700)
        self.setMinimumSize(760, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(_blue_banner(t("lo_title"), t("lo_banner"), "fa6s.broom"))

        top = QHBoxLayout()
        self.dirs = QListWidget()
        self.dirs.setFixedHeight(92)
        off = {leftovers.norm(p) for p in cfg.get("leftover_off", [])}
        for p in self.candidates():
            self._add_dir(p, leftovers.norm(p) not in off and not leftovers.is_drive(p))
        top.addWidget(self.dirs, 1)
        side = QVBoxLayout()
        self.add_btn = QPushButton(icon("fa6s.folder-plus", "primary"), t("lo_add_dir"))
        self.add_btn.clicked.connect(self._pick_dir)
        self.scan_btn = QPushButton(icon("fa6s.magnifying-glass", "fab_text" if theme.current_style == "material" else "white"), t("lo_scan"))
        self.scan_btn.setObjectName("primary")
        self.scan_btn.clicked.connect(self.scan)
        side.addWidget(self.add_btn)
        side.addWidget(self.scan_btn)
        side.addStretch()
        top.addLayout(side)
        lay.addLayout(top)

        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setFixedHeight(6)
        self.busy.setTextVisible(False)
        self.busy.hide()
        lay.addWidget(self.busy)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([t("file_name"), t("col_size"), t("lo_files"), t("lo_date"), t("lo_from")])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        hh = self.tree.header()
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, w in ((1, 100), (2, 80), (3, 110), (4, 210)):
            hh.resizeSection(c, w)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(1, Qt.DescendingOrder)
        self.tree.itemChanged.connect(lambda *_: self._count())
        self.tree.itemDoubleClicked.connect(lambda it, _c: self._show(it))
        lay.addWidget(self.tree, 1)

        opts = QHBoxLayout()
        self.old_btn = QPushButton(icon("fa6s.clock-rotate-left", "primary"), t("lo_tick_old"))
        self.old_btn.setToolTip(t("lo_tick_old_tip"))
        self.old_btn.clicked.connect(lambda: self._tick(lambda it: bool(it.data(4, Qt.UserRole + 1))))
        self.none_btn = QPushButton(icon("fa6s.square-minus", "secondary"), t("ft_none"))
        self.none_btn.clicked.connect(lambda: self._tick(lambda it: False))
        self.find = QLineEdit()
        self.find.setPlaceholderText(t("ad_search"))
        self.find.setFixedWidth(230)
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(self._filter)
        opts.addWidget(self.old_btn)
        opts.addWidget(self.none_btn)
        opts.addStretch()
        opts.addWidget(self.find)
        lay.addLayout(opts)

        bot = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        bot.addWidget(self.summary, 1)
        self.show_btn = QPushButton(icon("fa6s.folder-open", "warning"), t("lo_show"))
        self.show_btn.clicked.connect(lambda: self.tree.currentItem() and self._show(self.tree.currentItem()))
        self.del_btn = QPushButton(icon("fa6s.trash-can", "danger"), t("lo_recycle"))
        self.del_btn.setObjectName("danger")
        self.del_btn.clicked.connect(self.recycle)
        close = QPushButton(t("close"))
        close.clicked.connect(self.reject)
        for b in (self.show_btn, self.del_btn, close):
            bot.addWidget(b)
        lay.addLayout(bot)
        for b in (self.add_btn, self.scan_btn, self.old_btn, self.none_btn, self.show_btn, self.del_btn, close):
            b.setAutoDefault(False)
        self._count()

    # ── folders ────────────────────────────────────────────────
    def candidates(self) -> list[str]:
        c = self.cfg
        out = [c.get("save_path", ""), c.get("move_done_dir", "")]
        out += [x.get("path", "") for x in c.get("categories", [])]
        out += [x.get("path", "") for x in c.get("add_rules", [])]
        out += self.engine.save_paths()
        out += c.get("leftover_dirs", [])
        seen, res = set(), []
        for p in out:
            if p and os.path.isdir(p) and leftovers.norm(p) not in seen:
                seen.add(leftovers.norm(p))
                res.append(os.path.normpath(p))
        return res

    def _add_dir(self, path: str, on: bool) -> None:
        it = QListWidgetItem(self.icon("fa6s.folder", "warning"), path)
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.dirs.addItem(it)

    def _pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, t("choose_folder"), self.cfg.get("save_path", ""))
        if not d:
            return
        d = os.path.normpath(d)
        for i in range(self.dirs.count()):
            if leftovers.norm(self.dirs.item(i).text()) == leftovers.norm(d):
                self.dirs.item(i).setCheckState(Qt.Checked)
                return
        self.cfg["leftover_dirs"] = [*self.cfg.get("leftover_dirs", []), d]
        self._add_dir(d, True)

    def folders(self) -> list[str]:
        its = [self.dirs.item(i) for i in range(self.dirs.count())]
        self.cfg["leftover_off"] = [i.text() for i in its if i.checkState() != Qt.Checked]
        return [i.text() for i in its if i.checkState() == Qt.Checked]

    # ── search ─────────────────────────────────────────────────
    def _working(self, on: bool) -> None:
        self.busy.setVisible(on)
        for b in (self.scan_btn, self.add_btn, self.dirs, self.old_btn, self.none_btn, self.tree, self.show_btn):
            b.setEnabled(not on)
        self.del_btn.setEnabled(False)

    def scan(self) -> None:
        if self.job is not None:
            return
        folders = self.folders()
        self.tree.clear()
        if not folders:
            self.summary.setText(t("lo_no_dirs"))
            return
        self.busy.setRange(0, 0)
        self._working(True)
        self.job = _Scan(self.engine, folders, self)
        self.job.at.connect(lambda p: self.summary.setText(t("lo_looking", p[-90:])))
        self.job.done.connect(self._found)
        self.job.start()

    def _finish_job(self) -> None:
        job, self.job = self.job, None
        if job is not None:
            job.wait()
            job.deleteLater()
        self._working(False)

    def _found(self, res) -> None:
        self._finish_job()
        if isinstance(res, Exception):
            self.summary.setText(str(res))
            return
        self.fill(res)

    def fill(self, items) -> None:
        from .ui import fmt_size
        from . import widgets
        self.tree.blockSignals(True)
        self.tree.setSortingEnabled(False)
        for x in items:
            old = leftovers.origin(x.path, self.engine.history)
            it = _Row([x.path, fmt_size(x.size), str(x.files) if x.is_dir else "",
                       time.strftime("%d.%m.%Y", time.localtime(x.mtime)) if x.mtime else "—",
                       t("lo_removed", time.strftime("%d.%m.%Y", time.localtime(old.get("removed", 0)))) if old else "—"])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Unchecked)
            it.setIcon(0, widgets.folder_icon(False) if x.is_dir else widgets.file_icon(x.path))
            it.setToolTip(0, x.path)
            it.setData(1, Qt.UserRole, x.size)
            it.setData(2, Qt.UserRole, x.files)
            it.setData(3, Qt.UserRole, x.mtime)
            it.setData(4, Qt.UserRole, old.get("removed", 0) if old else 0)
            it.setData(4, Qt.UserRole + 1, bool(old))
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            it.setTextAlignment(2, Qt.AlignCenter)
            self.tree.addTopLevelItem(it)
        self.tree.setSortingEnabled(True)
        self.tree.blockSignals(False)
        self._filter()
        self._count()

    # ── list ───────────────────────────────────────────────────
    def _all(self) -> list[QTreeWidgetItem]:
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def chosen(self) -> list[QTreeWidgetItem]:
        """Ticked and visible: a row hidden by the search box is never deleted unseen."""
        return [i for i in self._all() if i.checkState(0) == Qt.Checked and not i.isHidden()]

    def _tick(self, want) -> None:
        self.tree.blockSignals(True)
        for i in self._all():
            i.setCheckState(0, Qt.Checked if want(i) and not i.isHidden() else Qt.Unchecked)
        self.tree.blockSignals(False)
        self._count()

    def _filter(self, *_):
        q = self.find.text().strip().lower()
        for i in self._all():
            i.setHidden(bool(q) and q not in i.text(0).lower())
        self._count()

    def _count(self) -> None:
        from .ui import fmt_size
        if self.job is not None:
            return
        al, ch = self._all(), self.chosen()

        def total(rows):
            return fmt_size(sum(i.data(1, Qt.UserRole) or 0 for i in rows))
        self.summary.setText(t("lo_summary", len(al), total(al), len(ch), total(ch)) if al else t("lo_none"))
        self.del_btn.setEnabled(bool(ch))
        self.old_btn.setEnabled(any(i.data(4, Qt.UserRole + 1) for i in al))
        self.none_btn.setEnabled(bool(ch))
        self.show_btn.setEnabled(bool(al))

    def _show(self, it) -> None:
        import subprocess
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        p = it.text(0)
        if os.name == "nt" and os.path.exists(p):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(p)))

    # ── Recycle Bin ────────────────────────────────────────────
    def recycle(self) -> None:
        from .ui import fmt_size
        ch = self.chosen()
        if not ch or self.job is not None:
            return
        size = fmt_size(sum(i.data(1, Qt.UserRole) or 0 for i in ch))
        if QMessageBox.question(self, t("lo_title"), t("lo_confirm", len(ch), size)) != QMessageBox.Yes:
            return
        self.busy.setRange(0, len(ch))
        self.busy.setValue(0)
        self._working(True)
        self.summary.setText(t("lo_recycling"))
        self.job = _Recycle(self.engine, [i.text(0) for i in ch], self)
        self.job.at.connect(self.busy.setValue)
        self.job.done.connect(self._recycled)
        self.job.start()

    def _recycled(self, ok, busy, left) -> None:
        self._finish_job()
        gone = set(ok)
        for i in self._all():
            if i.text(0) in gone:
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(i))
        self._count()
        msg = [t("lo_done", len(ok))]
        if busy:
            msg.append(t("lo_busy", len(busy)))
        if left:
            msg.append(t("lo_left", len(left)) + "\n" + "\n".join(left[:5]))
        QMessageBox.information(self, t("lo_title"), "\n\n".join(msg))

    def reject(self) -> None:
        if isinstance(self.job, _Recycle):          # let it finish: the result matters
            return
        if self.job is not None:
            self.job.stop = True
            self.job.done.disconnect()
            self.job.wait(10000)
            self.job = None
        self.folders()                              # remember the ticks
        super().reject()

    def showEvent(self, e):
        super().showEvent(e)
        if self.tree.topLevelItemCount() == 0 and self.job is None and self.folders():
            self.scan()
