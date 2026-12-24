"""Extra dialogs and editors: trackers, replace in trackers, categories, import.
Shared helpers (colours, icons, section titles) come from ui.py at runtime."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QRadioButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .i18n import t


def _ui():
    from . import ui
    return ui


def _buttons(dlg: QDialog, ok_text: str | None = None) -> QDialogButtonBox:
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = bb.button(QDialogButtonBox.Ok)
    ok.setObjectName("primary")
    if ok_text:
        ok.setText(ok_text)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


class TrackersDialog(QDialog):
    """Edit tracker URLs of one torrent; tiers are separated by blank lines."""
    def __init__(self, name: str, trackers: list[tuple[str, int]], parent=None):
        super().__init__(parent)
        ui = _ui()
        ui._theme_title_bar(self)
        self.setWindowTitle(t("trk_title"))
        self.setMinimumSize(640, 380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 16)
        head = ui._section(name); head.setWordWrap(True)
        lay.addWidget(head)
        hint = QLabel(t("trk_hint")); hint.setObjectName("meta"); hint.setWordWrap(True)
        lay.addWidget(hint)
        self.edit = QPlainTextEdit()
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        lines, prev = [], None
        for url, tier in sorted(trackers, key=lambda x: x[1]):
            if prev is not None and tier != prev:
                lines.append("")
            lines.append(url)
            prev = tier
        self.edit.setPlainText("\n".join(lines))
        lay.addWidget(self.edit, 1)
        lay.addWidget(_buttons(self))

    def result_trackers(self) -> list[tuple[str, int]]:
        out, tier = [], 0
        for line in self.edit.toPlainText().splitlines():
            line = line.strip()
            if not line:
                if out and out[-1][1] == tier:
                    tier += 1
                continue
            out.append((line, tier))
        return out


def replace_url(url: str, old: str, new: str, case: bool) -> str:
    """Find & replace inside one tracker URL (case-insensitive unless asked)."""
    if not old:
        return url
    if case:
        return url.replace(old, new)
    import re
    return re.sub(re.escape(old), lambda _m: new, url, flags=re.IGNORECASE)


class ReplaceTrackersDialog(QDialog):
    """Find & replace in tracker URLs of selected or all torrents (changed passkey, new domain,
    http → https) with a live preview: which torrents and which URLs change, and how."""
    def __init__(self, engine, selected: list[str], parent=None):
        super().__init__(parent)
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QCheckBox, QTreeWidget
        ui = _ui()
        ui._theme_title_bar(self)
        self.engine = engine
        self.selected = selected
        self.setWindowTitle(t("rep_title"))
        self.resize(900, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 14)
        lay.setSpacing(8)
        lay.addWidget(ui._section(t("rep_title"), "fa6s.right-left", "primary"))
        hint = QLabel(t("rep_hint")); hint.setObjectName("meta"); hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()
        self.find = QLineEdit()
        self.repl = QLineEdit()
        form.addRow(t("rep_find"), self.find)
        form.addRow(t("rep_with"), self.repl)
        lay.addLayout(form)
        opts = QHBoxLayout()
        self.case = QCheckBox(t("rep_case"))
        opts.addWidget(self.case)
        https = QPushButton(ui.icon("fa6s.lock", "success"), "http:// → https://")
        https.clicked.connect(lambda: (self.find.setText("http://"), self.repl.setText("https://")))
        opts.addWidget(https)
        opts.addStretch()
        self.sel = QRadioButton(t("rep_scope_sel", len(selected)))
        self.all = QRadioButton(t("rep_scope_all", len(engine.handles)))
        (self.sel if selected else self.all).setChecked(True)
        self.sel.setEnabled(bool(selected))
        opts.addWidget(self.sel)
        opts.addWidget(self.all)
        lay.addLayout(opts)

        lay.addWidget(ui._section(t("rep_preview"), "fa6s.eye", "info"))
        self.summary = QLabel(); self.summary.setTextFormat(Qt.RichText)
        lay.addWidget(self.summary)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([t("rep_col_was"), t("rep_col_now")])
        self.tree.setColumnWidth(0, 420)
        self.tree.setUniformRowHeights(True)
        lay.addWidget(self.tree, 1)
        self.bb = _buttons(self, t("rep_apply"))
        lay.addWidget(self.bb)

        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(250)
        self._timer.timeout.connect(self._preview)
        for w in (self.find, self.repl):
            w.textChanged.connect(lambda _=None: self._timer.start())
        for w in (self.case, self.sel, self.all):
            w.toggled.connect(lambda _=None: self._timer.start())
        self.changes: dict[str, list[tuple[str, int]]] = {}
        self._preview()

    def keys(self) -> list[str]:
        return list(self.selected) if self.sel.isChecked() else list(self.engine.handles)

    def _preview(self):
        from PySide6.QtWidgets import QTreeWidgetItem
        from PySide6.QtGui import QColor
        ui = _ui()
        C = ui.C
        old, new, case = self.find.text(), self.repl.text(), self.case.isChecked()
        self.tree.clear()
        self.changes = {}
        n_urls = n_dups = 0
        if old:
            for key in self.keys():
                try:
                    trs = self.engine.trackers_raw(key)
                    name = self.engine.handles[key].status().name or key
                except Exception:
                    continue
                out, seen, diff = [], set(), []
                for url, tier in trs:
                    nu = replace_url(url, old, new, case)
                    if nu in seen:                    # became the same as another tracker: keep one
                        n_dups += 1
                        diff.append((url, None))
                        continue
                    seen.add(nu)
                    out.append((nu, tier))
                    if nu != url:
                        diff.append((url, nu))
                if not diff:
                    continue
                self.changes[key] = out
                top = QTreeWidgetItem([name, t("rep_n_urls", len(diff))])
                top.setIcon(0, ui.widgets.torrent_icon("folder"))
                f = top.font(0); f.setBold(True); top.setFont(0, f)
                for was, now in diff:
                    ch = QTreeWidgetItem([was, now if now is not None else t("rep_dup")])
                    ch.setToolTip(0, was)
                    ch.setToolTip(1, now or "")
                    ch.setForeground(0, QColor(C["danger_text"] if ui.theme.current_name == "dark" else C["danger"]))
                    ch.setForeground(1, QColor(C["success_text"] if ui.theme.current_name == "dark" else C["success"]))
                    top.addChild(ch)
                    n_urls += 1
                self.tree.addTopLevelItem(top)
                top.setExpanded(len(self.changes) <= 30)
        if not old:
            self.summary.setText(t("rep_type"))
        elif not self.changes:
            self.summary.setText(t("rep_nothing"))
        else:
            self.summary.setText(t("rep_summary", n_urls, len(self.changes)) +
                                 (("  ·  " + t("rep_dups", n_dups)) if n_dups else ""))
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.changes))


class CategoriesEditor(QWidget):
    """Name + folder table for Settings."""
    def __init__(self, categories: list[dict], parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tbl = QTableWidget(0, 2)
        self.tbl.setHorizontalHeaderLabels([t("cat_name"), t("cat_path")])
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.setColumnWidth(0, 150)
        self.tbl.setMinimumHeight(140)
        for c in categories:
            self._add_row(c.get("name", ""), c.get("path", ""))
        lay.addWidget(self.tbl)
        row = QHBoxLayout()
        add = QPushButton(t("cat_add")); add.clicked.connect(self._new)
        browse = QPushButton(t("set_browse")); browse.clicked.connect(self._browse)
        rm = QPushButton(t("cat_remove")); rm.setObjectName("danger"); rm.clicked.connect(self._remove)
        row.addWidget(add); row.addWidget(browse); row.addStretch(); row.addWidget(rm)
        lay.addLayout(row)

    def _add_row(self, name: str, path: str):
        r = self.tbl.rowCount()
        self.tbl.insertRow(r)
        self.tbl.setItem(r, 0, QTableWidgetItem(name))
        self.tbl.setItem(r, 1, QTableWidgetItem(path))

    def _new(self):
        name, ok = QInputDialog.getText(self, t("set_grp_cats"), t("cat_prompt"))
        if ok and name.strip() and name.strip() not in [c["name"] for c in self.categories()]:
            self._add_row(name.strip(), "")
            self.tbl.selectRow(self.tbl.rowCount() - 1)

    def _browse(self):
        r = self.tbl.currentRow()
        if r < 0:
            return
        cur = self.tbl.item(r, 1).text() if self.tbl.item(r, 1) else ""
        d = QFileDialog.getExistingDirectory(self, t("choose_folder"), cur)
        if d:
            self.tbl.setItem(r, 1, QTableWidgetItem(d))

    def _remove(self):
        for r in sorted({i.row() for i in self.tbl.selectedItems()}, reverse=True):
            self.tbl.removeRow(r)

    def categories(self) -> list[dict]:
        out = []
        for r in range(self.tbl.rowCount()):
            name = (self.tbl.item(r, 0).text() if self.tbl.item(r, 0) else "").strip()
            if name:
                out.append({"name": name, "path": (self.tbl.item(r, 1).text() if self.tbl.item(r, 1) else "").strip()})
        return out


class AddRulesEditor(QWidget):
    """Settings → Folders → Rules: what new torrents get by their name or tracker (artcore/rules.py)."""
    COLS = ("ru_name", "ru_tracker", "ru_cat", "ru_path", "ru_tags")

    def __init__(self, rules: list[dict], categories, parent=None):
        super().__init__(parent)
        self.cat_names = categories                 # callable: the category table may have been edited meanwhile
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels([t(k) for k in self.COLS])
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        for c, w in ((0, 130), (1, 74), (2, 112), (4, 68)):
            self.tbl.setColumnWidth(c, w)
        self.tbl.setMinimumHeight(230)
        self.tbl.horizontalHeaderItem(0).setToolTip(t("ru_name_tip"))
        for r in rules:
            self._insert(self.tbl.rowCount(), r)
        lay.addWidget(self.tbl)
        row = QHBoxLayout()
        for key, slot, obj in (("cat_add", self._new, ""), ("set_browse", self._browse, ""),
                               ("tb_up", lambda: self._move(-1), ""), ("tb_down", lambda: self._move(1), ""),
                               ("cat_remove", self._remove, "danger")):
            if obj:
                row.addStretch()
            b = QPushButton(t(key))
            b.setObjectName(obj)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(b)
        lay.addLayout(row)

    def _insert(self, at: int, r: dict) -> None:
        from PySide6.QtWidgets import QComboBox
        self.tbl.insertRow(at)
        name = QTableWidgetItem(r.get("name", ""))
        name.setFlags(name.flags() | Qt.ItemIsUserCheckable)
        name.setCheckState(Qt.Checked if r.get("on", True) else Qt.Unchecked)
        name.setToolTip(t("ru_name_tip"))
        self.tbl.setItem(at, 0, name)
        self.tbl.setItem(at, 1, QTableWidgetItem(r.get("tracker", "")))
        cb = QComboBox()
        cb.addItem(t("cat_none"), "")
        cur = r.get("category", "")
        for c in dict.fromkeys([*self.cat_names(), *([cur] if cur else [])]):
            cb.addItem(c, c)
        cb.setCurrentIndex(max(0, cb.findData(cur)))
        self.tbl.setCellWidget(at, 2, cb)
        self.tbl.setItem(at, 3, QTableWidgetItem(r.get("path", "")))
        self.tbl.item(at, 3).setToolTip(r.get("path", ""))
        self.tbl.setItem(at, 4, QTableWidgetItem(", ".join(r.get("tags", []))))

    def _row(self, i: int) -> dict:
        def text(c):
            it = self.tbl.item(i, c)
            return it.text().strip() if it else ""
        return {"on": self.tbl.item(i, 0).checkState() == Qt.Checked, "name": text(0), "tracker": text(1).lower(),
                "category": self.tbl.cellWidget(i, 2).currentData() or "", "path": text(3),
                "tags": [x.strip() for x in text(4).split(",") if x.strip()]}

    def _new(self) -> None:
        self._insert(self.tbl.rowCount(), {})
        i = self.tbl.rowCount() - 1
        self.tbl.selectRow(i)
        self.tbl.editItem(self.tbl.item(i, 0))

    def _browse(self) -> None:
        i = self.tbl.currentRow()
        if i < 0:
            return
        d = QFileDialog.getExistingDirectory(self, t("choose_folder"), self._row(i)["path"])
        if d:
            self.tbl.item(i, 3).setText(d)

    def _move(self, step: int) -> None:
        i = self.tbl.currentRow()
        if i < 0 or not 0 <= i + step < self.tbl.rowCount():
            return
        r = self._row(i)
        self.tbl.removeRow(i)
        self._insert(i + step, r)
        self.tbl.selectRow(i + step)

    def _remove(self) -> None:
        if self.tbl.currentRow() >= 0:
            self.tbl.removeRow(self.tbl.currentRow())

    def rules(self) -> list[dict]:
        """Rows without any condition are dropped: they would never fit anything."""
        return [r for r in (self._row(i) for i in range(self.tbl.rowCount())) if r["name"] or r["tracker"]]


class TrackerRulesEditor(QWidget):
    """Per-tracker rules for Settings: H&R (min seeding hours / ratio) and shared speed limits."""
    COLS = ("tr_host", "tr_min_hours", "tr_min_ratio", "tr_dl", "tr_ul")

    def __init__(self, rules: dict, hosts: list[str], parent=None):
        super().__init__(parent)
        self.hosts = [h for h in hosts if h and h != "DHT"]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels([t(k) for k in self.COLS])
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, len(self.COLS)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tbl.setMinimumHeight(130)
        for host, r in sorted(rules.items()):
            self._add_row(host, r)
        lay.addWidget(self.tbl)
        row = QHBoxLayout()
        add = QPushButton(t("cat_add")); add.clicked.connect(self._new)
        rm = QPushButton(t("cat_remove")); rm.setObjectName("danger"); rm.clicked.connect(self._remove)
        row.addWidget(add); row.addStretch(); row.addWidget(rm)
        lay.addLayout(row)

    def _add_row(self, host: str, r: dict):
        from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox
        i = self.tbl.rowCount()
        self.tbl.insertRow(i)
        self.tbl.setItem(i, 0, QTableWidgetItem(host))
        hours = QSpinBox(); hours.setRange(0, 10000); hours.setValue(int(r.get("min_hours", 0)))
        hours.setSpecialValueText("—")
        ratio = QDoubleSpinBox(); ratio.setRange(0, 100); ratio.setSingleStep(0.1)
        ratio.setValue(float(r.get("min_ratio", 0))); ratio.setSpecialValueText("—")
        dl = QSpinBox(); dl.setRange(0, 10_000_000); dl.setValue(int(r.get("dl_limit", 0))); dl.setSpecialValueText("∞")
        ul = QSpinBox(); ul.setRange(0, 10_000_000); ul.setValue(int(r.get("ul_limit", 0))); ul.setSpecialValueText("∞")
        for c, w in enumerate((hours, ratio, dl, ul), start=1):
            self.tbl.setCellWidget(i, c, w)

    def _new(self):
        have = {h for h in self.rules()}
        choices = [h for h in self.hosts if h not in have]
        host, ok = QInputDialog.getItem(self, t("set_grp_trackers"), t("tr_host_prompt"),
                                        choices or [""], 0, True)
        host = host.strip().lower().removeprefix("www.")
        if ok and host and host not in have:
            self._add_row(host, {})
            self.tbl.selectRow(self.tbl.rowCount() - 1)

    def _remove(self):
        for r in sorted({i.row() for i in self.tbl.selectionModel().selectedRows()}, reverse=True):
            self.tbl.removeRow(r)

    def rules(self) -> dict:
        out = {}
        for r in range(self.tbl.rowCount()):
            host = (self.tbl.item(r, 0).text() if self.tbl.item(r, 0) else "").strip().lower()
            if not host:
                continue
            w = [self.tbl.cellWidget(r, c) for c in range(1, len(self.COLS))]
            out[host] = {"min_hours": w[0].value(), "min_ratio": round(w[1].value(), 2),
                         "dl_limit": w[2].value(), "ul_limit": w[3].value()}
        return out


class TagsDialog(QDialog):
    """Check the tags of the selected torrents; new tags can be typed in."""
    def __init__(self, all_tags: list[str], checked: set[str], partial: set[str], parent=None):
        super().__init__(parent)
        _ui()._theme_title_bar(self)
        self.setWindowTitle(t("tags_title"))
        self.setMinimumWidth(360)
        lay = QVBoxLayout(self)
        self.lst = QListWidget()
        for tag in all_tags:
            self._add(tag, Qt.Checked if tag in checked else Qt.PartiallyChecked if tag in partial else Qt.Unchecked)
        lay.addWidget(self.lst, 1)
        row = QHBoxLayout()
        self.new = QLineEdit(); self.new.setPlaceholderText(t("tags_new"))
        self.new.returnPressed.connect(self._add_new)
        b = QPushButton(t("cat_add")); b.clicked.connect(self._add_new)
        row.addWidget(self.new, 1); row.addWidget(b)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _add(self, tag: str, state):
        it = QListWidgetItem(tag)
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(state)
        self.lst.addItem(it)

    def _add_new(self):
        tag = self.new.text().strip()
        if tag and not self.lst.findItems(tag, Qt.MatchFixedString):
            self._add(tag, Qt.Checked)
        self.new.clear()

    def states(self) -> dict[str, Qt.CheckState]:
        return {self.lst.item(i).text(): self.lst.item(i).checkState() for i in range(self.lst.count())}


def folder_row(parent: QWidget, value: str) -> tuple[QHBoxLayout, QLineEdit]:
    """Line edit + Browse button for a folder setting."""
    edit = QLineEdit(value)
    edit.setPlaceholderText(t("folder_off"))
    btn = QPushButton(t("set_browse"))

    def pick():
        d = QFileDialog.getExistingDirectory(parent, t("choose_folder"), edit.text())
        if d:
            edit.setText(d)
    btn.clicked.connect(pick)
    row = QHBoxLayout()
    row.addWidget(edit, 1)
    row.addWidget(btn)
    return row, edit


class ImportDialog(QDialog):
    """Import torrents from qBittorrent / BitComet with a preview list."""
    SOURCES = (("qBittorrent", ("qbittorrent.exe", "qbittorrent")), ("BitComet", ("bitcomet.exe",)))

    def __init__(self, engine, cfg: dict, parent=None):
        super().__init__(parent)
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QCheckBox, QComboBox
        from . import importers
        ui = _ui()
        ui._theme_title_bar(self)
        self.Qt, self.importers, self.engine, self.cfg = Qt, importers, engine, cfg
        self.cands: list = []
        self.imported = 0
        self.setWindowTitle(t("imp_title"))
        self.resize(900, 600)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 16)
        lay.addWidget(ui._section(t("imp_title")))

        form = QFormLayout()
        self.source = QComboBox()
        for name, _ in self.SOURCES:
            self.source.addItem(name)
        self.source.currentIndexChanged.connect(self._source_changed)
        form.addRow(t("imp_source"), self.source)
        frow, self.folder = folder_row(self, "")
        scan = QPushButton(t("imp_scan")); scan.setObjectName("primary"); scan.clicked.connect(self.scan)
        frow.addWidget(scan)
        form.addRow(t("imp_folder"), frow)
        lay.addLayout(form)

        self.warn = QLabel(); self.warn.setWordWrap(True)
        lay.addWidget(self.warn)

        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels([t("file_name"), t("imp_col_size"), t("imp_col_path"),
                                            t("cat_menu"), t("imp_col_note")])
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, w in ((1, 90), (2, 220), (3, 90), (4, 200)):
            self.tbl.setColumnWidth(c, w)
        lay.addWidget(self.tbl, 1)
        self.count = QLabel(); self.count.setObjectName("meta")
        lay.addWidget(self.count)

        opts = QFormLayout()
        self.recheck = QCheckBox(t("imp_recheck"))
        self.paused = QCheckBox(t("imp_paused"))
        opts.addRow(self.recheck)
        opts.addRow(self.paused)
        drow, self.default = folder_row(self, cfg.get("save_path", ""))
        opts.addRow(t("imp_default"), drow)
        lay.addLayout(opts)
        lay.addWidget(_buttons(self, t("imp_btn")))
        self._source_changed()

    def _source_changed(self):
        idx = self.source.currentIndex()
        dirs = self.importers.qbittorrent_dirs() if idx == 0 else self.importers.bitcomet_dirs()
        self.folder.setText(dirs[0] if dirs else "")
        bc = idx == 1
        self.recheck.setChecked(bc)
        self.recheck.setEnabled(not bc)
        self.recheck.setToolTip(t("imp_recheck_bc") if bc else "")
        self.scan()

    def scan(self):
        ui = _ui()
        Qt = self.Qt
        name, procs = self.SOURCES[self.source.currentIndex()]
        msgs = []
        if self.importers.client_running(procs):
            msgs.append(f'<span style="color:{ui.C["danger"]}">{t("imp_running", name)}</span>')
        if self.source.currentIndex() == 1:
            msgs.append(t("imp_recheck_bc"))
        folder = self.folder.text().strip()
        self.cands = []
        if folder and os.path.isdir(folder):
            self.cands = (self.importers.scan_qbittorrent(folder) if self.source.currentIndex() == 0
                          else self.importers.scan_bitcomet(folder))
        else:
            msgs.append(t("imp_not_found"))
        self.warn.setText("<br>".join(msgs))
        self.warn.setVisible(bool(msgs))

        self.tbl.setRowCount(len(self.cands))
        for r, c in enumerate(self.cands):
            dup = c.info_hash in self.engine.handles
            broken = c.note.startswith("error:") or (not c.torrent_file and not c.resume_file)
            if dup:
                note = t("imp_already")
            elif c.note.startswith("error:"):
                note = t("imp_note_error", c.note[6:])
            else:
                note = t("imp_note_" + c.note) if c.note else ""
            vals = (c.name, ui.fmt_size(c.size) if c.size else "", c.save_path, c.category, note)
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if col == 0:
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Unchecked if (dup or broken) else Qt.Checked)
                    if dup or broken:
                        it.setFlags(it.flags() & ~Qt.ItemIsEnabled)
                if col == 4 and note:
                    it.setToolTip(note)
                    it.setForeground(ui.QColor(ui.C["danger" if broken else "secondary"]))
                self.tbl.setItem(r, col, it)
        self.count.setText(t("imp_found", len(self.cands)))

    def run_import(self) -> tuple[int, int]:
        Qt = self.Qt
        done = skipped = 0
        default = self.default.text().strip() or self.cfg.get("save_path", "")
        cats = {c["name"] for c in self.cfg.get("categories", [])}
        for r, c in enumerate(self.cands):
            it = self.tbl.item(r, 0)
            if it is None or it.checkState() != Qt.Checked:
                continue
            try:
                atp = self.importers.build_params(c, default, self.recheck.isChecked(), self.paused.isChecked())
                key = self.engine.add_params(atp)
                if c.category:
                    self.engine.set_category(key, c.category)
                    if c.category not in cats:
                        self.cfg.setdefault("categories", []).append({"name": c.category, "path": ""})
                        cats.add(c.category)
                done += 1
            except Exception as e:
                skipped += 1
                self.engine._log("error", f"import {c.name}: {e}")
        return done, skipped


# ============================================================
#  Open from address (BitComet style): http(s) links, magnets, info-hashes
# ============================================================

def address_items(text: str) -> tuple[list[str], list[str]]:
    """Recognised items (links, magnets, hashes turned into magnets, local .torrent paths)
    and the lines that are none of these."""
    from .panels import items_from_text
    good, bad = [], []
    for line in (text or "").replace("\r", "\n").split("\n"):
        s = line.strip()
        if not s:
            continue
        found = items_from_text(s)
        if found:
            good += found
        else:
            bad.append(s)
    return list(dict.fromkeys(good)), bad


def _clipboard_addresses() -> str:
    """Clipboard text if it holds only links / magnets / hashes (not ordinary text, not paths)."""
    from PySide6.QtGui import QGuiApplication
    clip = (QGuiApplication.clipboard().text() or "").strip()
    if not clip or len(clip) > 200_000:
        return ""
    lines = [l.strip() for l in clip.replace("\r", "\n").split("\n") if l.strip()]
    def remote(s: str) -> bool:
        low = s.lower()
        return (low.startswith(("magnet:?", "http://", "https://"))
                or (len(s) in (40, 64) and all(c in "0123456789abcdefABCDEF" for c in s)))
    return "\n".join(lines) if lines and all(remote(l) for l in lines) else ""


class AddressDialog(QDialog):
    """«Open from address»: several lines, each a .torrent link, a magnet or an info-hash."""
    def __init__(self, parent=None):
        super().__init__(parent)
        ui = _ui()
        ui._theme_title_bar(self)
        self.setWindowTitle(t("addr_title"))
        self.setWindowIcon(ui.icon("fa6s.magnet", "ic_magnet"))
        self.setMinimumSize(560, 360)
        self.items: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 14, 20, 16)
        lay.setSpacing(6)
        lay.addWidget(QLabel(t("addr_intro")))
        for ic, color, key in (("fa6s.link", "primary", "addr_http"),
                               ("fa6s.magnet", "ic_magnet", "addr_magnet"),
                               ("fa6s.hashtag", "success", "addr_hash")):
            row = QHBoxLayout()
            row.setContentsMargins(12, 0, 0, 0)
            pic = QLabel()
            pic.setPixmap(ui.icon(ic, color).pixmap(14, 14))
            row.addWidget(pic)
            row.addWidget(QLabel(t(key)), 1)
            lay.addLayout(row)
        self.edit = QPlainTextEdit()
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.edit.setPlaceholderText(t("addr_placeholder"))
        self.edit.setPlainText(_clipboard_addresses())
        lay.addSpacing(4)
        lay.addWidget(self.edit, 1)
        self.status = QLabel()
        self.status.setObjectName("meta")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.bb = _buttons(self)
        lay.addWidget(self.bb)
        self.edit.textChanged.connect(self._update)
        self._update()
        self.edit.setFocus()
        self.edit.moveCursor(QTextCursor.End)

    def _update(self):
        good, bad = address_items(self.edit.toPlainText())
        parts = []
        if good:
            parts.append(t("addr_found", len(good)))
        if bad:
            sample = bad[0] if len(bad[0]) <= 60 else bad[0][:57] + "…"
            parts.append(t("addr_bad", len(bad), sample))
        self.status.setText("   ".join(parts))
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(good))

    def accept(self):
        self.items, _bad = address_items(self.edit.toPlainText())
        if self.items:
            super().accept()
