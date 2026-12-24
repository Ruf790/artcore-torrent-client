"""NFO / text / picture preview from the Files tab (1.0.66)."""
from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QFontDatabase, QImageReader, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QStackedWidget,
                               QVBoxLayout)

from .i18n import t

TEXT = {".nfo", ".diz", ".txt", ".log", ".cue", ".m3u", ".m3u8", ".md", ".sfv", ".md5", ".srt", ".ini"}
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
TEXT_MAX = 2 * 1024 * 1024


def can_view(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in TEXT | IMAGE


def read_text(path: str) -> str:
    """NFO art is DOS (cp437), other old texts in Russian releases are cp1251."""
    with open(path, "rb") as f:
        raw = f.read(TEXT_MAX)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        s = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        if len(raw) == TEXT_MAX and e.start > len(raw) - 4:        # cut inside a character
            s = raw[:e.start].decode("utf-8-sig")
        else:
            art = os.path.splitext(path)[1].lower() in (".nfo", ".diz") and _looks_dos(raw)
            s = raw.decode("cp437" if art else "cp1251", "replace")
    return s.replace("\r\n", "\n").replace("\r", "\n")


def _looks_dos(raw: bytes) -> bool:
    """Blocks and frames (B0–DF in cp437) against Cyrillic letters (C0–FF in cp1251)."""
    high = [b for b in raw if b >= 0x80]
    if not high:
        return True
    blocks = sum(1 for b in high if 0xB0 <= b <= 0xDF)
    small = sum(1 for b in high if b >= 0xE0)                      # lower-case letters of a cp1251 text
    return blocks > small


class ViewerDialog(QDialog):
    """files: [(name, path on disk)] — ← / → go through all viewable files of the torrent."""

    def __init__(self, files: list[tuple[str, str]], start: int = 0, parent=None):
        super().__init__(parent)
        from .ui import _theme_title_bar, icon
        _theme_title_bar(self)
        self.files, self.i = files, start
        self.resize(900, 720)
        self.setMinimumSize(480, 360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        self.stack = QStackedWidget()
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        f = QFont(next((n for n in ("Cascadia Mono", "Consolas", "Lucida Console", "DejaVu Sans Mono")
                        if n in QFontDatabase.families()), "monospace"))
        f.setStyleHint(QFont.Monospace)
        self.text.setStyleSheet(f"font-family: '{f.family()}'; font-size: 10pt;")
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.pic)
        self.stack.addWidget(self.text)
        self.stack.addWidget(self.scroll)
        lay.addWidget(self.stack, 1)
        row = QHBoxLayout()
        self.info = QLabel()
        self.info.setObjectName("meta")
        self.prev = QPushButton(icon("fa6s.arrow-left", "secondary"), "")
        self.next = QPushButton(icon("fa6s.arrow-right", "secondary"), "")
        self.prev.setToolTip(t("vw_prev"))
        self.next.setToolTip(t("vw_next"))
        self.prev.clicked.connect(lambda: self.go(-1))
        self.next.clicked.connect(lambda: self.go(1))
        close = QPushButton(t("close"))
        close.clicked.connect(self.accept)
        row.addWidget(self.info, 1)
        for b in (self.prev, self.next, close):
            b.setAutoDefault(False)
            row.addWidget(b)
        lay.addLayout(row)
        for key, step in (("Left", -1), ("Right", 1), ("PgUp", -1), ("PgDown", 1)):
            sc = QShortcut(QKeySequence(key), self)
            sc.activated.connect(lambda s=step: self.go(s))
        self._img: QPixmap | None = None
        self.load()

    def go(self, step: int) -> None:
        if 0 <= self.i + step < len(self.files):
            self.i += step
            self.load()

    def load(self) -> None:
        from .ui import fmt_size
        name, path = self.files[self.i]
        self.setWindowTitle(os.path.basename(name))
        extra, self._img = "", None
        try:
            size = os.path.getsize(path)
            if os.path.splitext(path)[1].lower() in IMAGE:
                rd = QImageReader(path)
                rd.setAutoTransform(True)
                rd.setDecideFormatFromContent(True)
                dim = rd.size()
                if dim.width() * dim.height() > 60_000_000:             # huge scans: decode smaller
                    rd.setScaledSize(dim.scaled(QSize(6000, 6000), Qt.KeepAspectRatio))
                img = rd.read()
                if img.isNull():
                    raise ValueError(rd.errorString())
                self._img = QPixmap.fromImage(img)
                extra = f" · {dim.width()}×{dim.height()}"
                self.stack.setCurrentWidget(self.scroll)
                self._fit()
            else:
                self.text.setPlainText(read_text(path))
                self.stack.setCurrentWidget(self.text)
                if size > TEXT_MAX:
                    extra = " · " + t("vw_cut", fmt_size(TEXT_MAX))
            head = fmt_size(size)
        except (OSError, ValueError) as e:
            self.text.setPlainText(t("vw_fail", e))
            self.stack.setCurrentWidget(self.text)
            head = "—"
        self.info.setText(f"{self.i + 1} / {len(self.files)} · {name} · {head}{extra}")
        self.info.setToolTip(path)
        self.prev.setEnabled(self.i > 0)
        self.next.setEnabled(self.i < len(self.files) - 1)

    def _fit(self) -> None:
        if self._img is None:
            return
        room = self.scroll.viewport().size() - QSize(4, 4)
        pm = self._img
        if pm.width() > room.width() or pm.height() > room.height():
            ratio = self.devicePixelRatioF()
            pm = pm.scaled(room * ratio, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pm.setDevicePixelRatio(ratio)
        self.pic.setPixmap(pm)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def showEvent(self, e):
        super().showEvent(e)
        self._fit()
