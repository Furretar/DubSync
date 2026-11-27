"""DubSync GUI: reference video + several dubs + their CC subtitles -> synced MKVs.
Tabs: Reference Video / Dub Video/Audio / Subtitles / Sync & Mux / Check."""
import json
import os
import subprocess
import sys
import time
import traceback

from PySide6.QtCore import QObject, Qt, QThread, Signal, QRectF, QPointF, QSize, QEvent, QRect, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QPalette, QPolygonF, QIcon, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit,
    QPushButton, QFileDialog, QTableWidget, QTableWidgetItem, QHeaderView, QComboBox, QCheckBox,
    QTabWidget, QPlainTextEdit, QSplitter, QAbstractItemView, QProgressBar, QMessageBox, QSpinBox, QDialog,
    QFrame, QStackedWidget, QSizePolicy, QListWidget, QListWidgetItem, QCompleter, QStyledItemDelegate, QStyle)

from .project import media_in, natural_key, Project, DubSource, SUB_MODES
from .languages import (normalize as lang_code, name as lang_name, first_audio_language,
                        audio_tracks, subtitle_tracks, TABLE_URL)
from .library import ep_label

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.environ.get("DUBSYNC_STATE") or os.path.join(os.path.expanduser("~"), ".dubsync_project.json")
SUB_EXT = (".srt", ".ass", ".ssa", ".vtt", ".sup")

# Yabai Search palette
BG, SURFACE, SURFACE2 = QColor("#201c23"), QColor("#2a2530"), QColor("#342e3b")
BORDER, TEXT, MUTED = QColor("#433b4b"), QColor("#ece6f0"), QColor("#a49cab")
ACCENT, ON_ACCENT, SELECT = QColor("#ffca28"), QColor("#000000"), QColor("#f4d369")
OK, BAD = QColor("#7fcf8f"), QColor("#ef6f6c")
SEG = [QColor("#ffca28"), QColor("#b48ead"), QColor("#88c0d0"), QColor("#a3be8c"), QColor("#d08770")]

ICONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons").replace("\\", "/")   # white spinner arrows
QSS = f"""
QWidget {{ background: {BG.name()}; color: {TEXT.name()}; font-size: 10pt; }}
QLabel {{ background: transparent; }}
QCheckBox {{ background: transparent; }}
QLabel#muted {{ color: {MUTED.name()}; }}
QLabel#title {{ color: {ACCENT.name()}; font-size: 15pt; font-weight: 600; }}
QLineEdit, QComboBox, QSpinBox {{ background: {SURFACE.name()}; border: 1px solid {BORDER.name()};
    border-radius: 6px; padding: 5px 8px; selection-background-color: {SELECT.name()}; selection-color: black; }}
QSpinBox::up-button, QSpinBox::down-button {{ background: transparent; border: none; width: 16px; }}
QSpinBox::up-arrow {{ image: url({ICONS}/arrow-up.svg); width: 10px; height: 6px; }}
QSpinBox::down-arrow {{ image: url({ICONS}/arrow-down.svg); width: 10px; height: 6px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {ACCENT.name()}; }}
QComboBox QAbstractItemView {{ background: {SURFACE.name()}; selection-background-color: {SURFACE2.name()}; }}
QPushButton {{ background: transparent; color: {ACCENT.name()}; border: 1px solid {ACCENT.name()};
    border-radius: 6px; padding: 5px 14px; }}
QPushButton:hover {{ background: {SURFACE2.name()}; }}
QPushButton:disabled {{ color: {MUTED.name()}; border-color: {BORDER.name()}; }}
QPushButton#primary {{ background: {ACCENT.name()}; color: {ON_ACCENT.name()}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {SELECT.name()}; }}
QPushButton#icon {{ border: none; color: {MUTED.name()}; padding: 4px 8px; }}
QPushButton#icon:hover {{ color: {ACCENT.name()}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {BORDER.name()}; }}
QTabBar::tab {{ background: transparent; color: {MUTED.name()}; padding: 9px 18px; border: none;
    border-bottom: 2px solid transparent; font-size: 10.5pt; }}
QTabBar::tab:selected {{ color: {TEXT.name()}; border-bottom: 2px solid {ACCENT.name()}; }}
QTabBar::tab:hover {{ color: {TEXT.name()}; }}
QTableWidget {{ background: {SURFACE.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px;
    gridline-color: {SURFACE2.name()}; alternate-background-color: #2f2935; }}
QTableWidget::item:selected, QListWidget::item:selected {{ background: #5a4a1c; color: {TEXT.name()}; }}
QHeaderView::section {{ background: {SURFACE.name()}; color: {MUTED.name()}; border: none;
    border-bottom: 1px solid {BORDER.name()}; padding: 6px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {BORDER.name()}; border-radius: 4px; }}
QCheckBox::indicator:checked {{ background: {ACCENT.name()}; border-color: {ACCENT.name()}; image: url({ICONS}/check-x.svg); }}
QProgressBar {{ background: {SURFACE.name()}; border: none; border-radius: 4px; height: 8px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT.name()}; border-radius: 4px; }}
QPlainTextEdit {{ background: {SURFACE.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}
QFrame#card {{ background: {SURFACE.name()}; border: 1px solid {BORDER.name()}; border-radius: 10px; }}
QSplitter::handle {{ background: {SURFACE2.name()}; border-radius: 1px; }}
QSplitter::handle:vertical {{ height: 3px; margin: 3px 0; }}
QSplitter::handle:horizontal {{ width: 3px; margin: 0 3px; }}
QSplitter::handle:hover {{ background: {ACCENT.name()}; }}
"""


def mmss(t):
    t = max(0, t or 0)
    return f"{int(t // 60)}:{int(t % 60):02d}"


# ---------------------------------------------------------------- small widgets
class FolderBar(QWidget):
    changed = Signal(str)

    def __init__(self, label, placeholder="Choose a folder…", where=None, where_first=False):
        """where(): the folder Open Directory shows when the box is empty (where_first: always,
        if it gives one)."""
        super().__init__()
        self.where, self.where_first = where, where_first
        h = QHBoxLayout(self); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)
        lab = QLabel(label); lab.setMinimumWidth(150)
        self.edit = QLineEdit(); self.edit.setPlaceholderText(placeholder)
        self._last = ""
        # only a real change counts: leaving the box (focus moves to a dialog, another tab...)
        # used to re-send the same folder, which reset the files dropped in by hand
        self.edit.editingFinished.connect(lambda: self._emit(self.edit.text().strip()))
        clear = QPushButton("✕"); clear.setObjectName("icon"); clear.setToolTip("Clear")
        clear.clicked.connect(lambda: (self.edit.clear(), self._emit("")))
        self.open_b = QPushButton("Open Directory"); self.open_b.clicked.connect(self.open_dir)
        browse = QPushButton("Browse…"); browse.clicked.connect(self.browse)
        for w in (lab, self.edit, clear, self.open_b, browse):
            h.addWidget(w)
        h.setStretch(1, 1)

    def _emit(self, t):
        if t != self._last:
            self._last = t
            self.changed.emit(t)

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, "Folder", self.edit.text() or os.path.expanduser("~"))
        if d:
            self.edit.setText(d)
            self._last = None            # choosing a folder again rescans it
            self._emit(d)

    def open_dir(self):
        w = self.where() if self.where else ""
        d = (w or self.text()) if self.where_first else (self.text() or w)
        if not d or not os.path.isdir(d):
            QMessageBox.information(self, "DubSync", "There is no folder to open yet.")
            return
        if os.name == "nt":
            os.startfile(d)  # noqa
        else:
            subprocess.Popen(["xdg-open", d])

    def text(self):
        return self.edit.text().strip()

    def set(self, v):
        self.edit.setText(v or "")
        self._last = (v or "").strip()


class DropList(QListWidget):
    """Subtitle files, one per row against the dub files beside it. Files can be dropped in
    from Explorer and dragged up and down; Delete removes the selected rows."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.model().rowsMoved.connect(lambda *a: self.changed.emit())

    def paths(self):
        return [self.item(i).data(Qt.UserRole) for i in range(self.count())]

    def set_paths(self, paths):
        self.clear()
        for p in paths:
            self.add_path(p)

    def add_path(self, p, row=None):
        it = QListWidgetItem(os.path.basename(p))
        it.setData(Qt.UserRole, p)
        it.setToolTip(p)
        if row is None:
            self.addItem(it)
        else:
            self.insertItem(row, it)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            for f in media_in([u.toLocalFile() for u in e.mimeData().urls()], SUB_EXT):
                self.add_path(f)           # dropped files go after the current list
            e.acceptProposedAction()
            self.changed.emit()
        else:
            super().dropEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            for it in self.selectedItems():
                self.takeItem(self.row(it))
            self.changed.emit()
        else:
            super().keyPressEvent(e)


class TrackCombo(QComboBox):
    """Track 1, Track 2, ... with "+ Add track" as the last item."""
    addRequested = Signal()
    ADD = "+ Add track"

    def __init__(self):
        super().__init__()
        self.setMinimumWidth(200)
        self.activated.connect(lambda i: self.addRequested.emit() if i == self.n_tracks() else None)

    def n_tracks(self):
        return max(0, self.count() - 1)

    def set_tracks(self, n, current):
        self.blockSignals(True)
        self.clear()
        self.addItems([f"Track {k + 1}" for k in range(n)] + [self.ADD])
        self.setCurrentIndex(max(0, min(current, n - 1)))
        self.blockSignals(False)


TOP_LANGUAGES = ["eng", "jpn", "zho", "kor", "spa", "fra", "deu", "por", "ita", "rus"]


class LanguageBox(QComboBox):
    """The 10 most common dub languages by name. Any other ISO 639-3 language comes from the
    code box (or the dropped files) and is added to the list while it is selected."""
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        self.setPlaceholderText("Choose a language")
        for code in TOP_LANGUAGES:
            self.addItem(lang_name(code), code)
        self.activated.connect(lambda i: self.picked.emit(self.itemData(i) or ""))

    def set_code(self, code):
        self.blockSignals(True)
        code = lang_code(code) if code else ""
        for i in range(self.count() - 1, len(TOP_LANGUAGES) - 1, -1):   # drop an earlier extra language
            if self.itemData(i) != code:
                self.removeItem(i)
        i = self.findData(code) if code else -1
        if code and i < 0:
            self.addItem(lang_name(code) or code, code)
            i = self.count() - 1
        self.setCurrentIndex(i)
        self.blockSignals(False)


class DropPage(QWidget):
    """A tab page that takes files or folders dropped from Explorer."""
    dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        if paths:
            self.dropped.emit(paths)
            e.acceptProposedAction()


def card(*widgets, margins=14):
    f = QFrame(); f.setObjectName("card")
    v = QVBoxLayout(f); v.setContentsMargins(margins, margins, margins, margins); v.setSpacing(10)
    for w in widgets:
        (v.addLayout if hasattr(w, "addWidget") and not isinstance(w, QWidget) else v.addWidget)(w)
    return f


def table(headers, stretch=()):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    hh = t.horizontalHeader()
    # every column can be dragged wider or narrower; the first rows set sensible widths
    hh.setSectionResizeMode(QHeaderView.Interactive)
    # the last column fills the rest only when it is the wide one; otherwise the wide column gets it
    hh.setStretchLastSection(not stretch or len(headers) - 1 in stretch)
    hh.setMinimumSectionSize(24)
    t._stretch, t._fitted = tuple(stretch), False

    def fit():
        if t._fitted or t.rowCount() == 0 or not t.isVisible():
            return                                 # widths need the table on screen
        t._fitted = True
        t.resizeColumnsToContents()
        cols = [c for c in t._stretch if c < t.columnCount() - 1]
        free = t.viewport().width() - sum(t.columnWidth(c) for c in range(t.columnCount()))
        if cols and free > 0:                      # the wide columns share the room left
            for c in cols:
                t.setColumnWidth(c, t.columnWidth(c) + free // len(cols))
        for c in range(t.columnCount() - 1):      # very long names do not push the rest away
            t.setColumnWidth(c, min(t.columnWidth(c), max(160, t.viewport().width() // 2)))
    def fill_width():
        """Until the user drags a column, the wide columns take whatever room is left."""
        if t._user_sized or not t._fitted:
            return
        cols = [c for c in t._stretch if c < t.columnCount()]
        if not cols:
            return
        others = sum(t.columnWidth(c) for c in range(t.columnCount()) if c not in cols)
        room = t.viewport().width() - others
        if room > 40 * len(cols):
            t._adjusting = True
            for c in cols:
                t.setColumnWidth(c, room // len(cols))
            t._adjusting = False

    def user_sized(*_):
        if not getattr(t, "_adjusting", False) and QApplication.mouseButtons() & Qt.LeftButton:
            t._user_sized = True
            hh.setStretchLastSection(True)       # no empty space after the columns either way
    t._user_sized = False
    hh.sectionResized.connect(user_sized)
    t.model().rowsInserted.connect(lambda *a: QTimer.singleShot(0, lambda: (fit(), fill_width())))
    t._fit_on_show = _OnShow(t, lambda: (fit(), fill_width()))
    return t


class _OnShow(QObject):
    def __init__(self, w, fn):
        super().__init__(w)
        self.fn = fn
        w.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Show, QEvent.Resize):
            QTimer.singleShot(0, self.fn)
        return False


TOP, BOTTOM = -10 ** 9, 10 ** 9


def move_block(items, rows, step):
    """items with the selected rows moved one place up (-1) or down (+1) as a block:
    (new items, new rows); unchanged when the block already touches that end."""
    rows = sorted(rows)
    if not rows:
        return list(items), rows
    if abs(step) == 1 and ((step < 0 and rows[0] == 0) or (step > 0 and rows[-1] == len(items) - 1)):
        return list(items), rows
    if abs(step) > 1:                       # TOP / BOTTOM: the block goes to that end
        block = [items[r] for r in rows]
        rest = [x for k, x in enumerate(items) if k not in set(rows)]
        if step < 0:
            return block + rest, list(range(len(block)))
        return rest + block, list(range(len(rest), len(items)))
    sel = set(rows)
    out = list(items)
    for r in (rows if step < 0 else reversed(rows)):
        n = r + step
        if n not in sel:
            out[r], out[n] = out[n], out[r]
        sel.discard(r); sel.add(n)
    return out, [r + step for r in rows]


def icon_button(svg, tip, fn):
    b = QPushButton(); b.setObjectName("icon"); b.setIconSize(QSize(20, 20)); b.setCursor(Qt.PointingHandCursor)
    b.setIcon(QIcon(os.path.join(ICONS, svg))); b.setToolTip(tip); b.clicked.connect(fn)
    return b


class ClearButton(QPushButton):
    """Red trash: removes everything in the tab. Grey while rows are selected: removes
    only those, and up/down buttons (or Ctrl+Up/Down) move them."""

    def __init__(self, what, move=None, sort=None):
        super().__init__()
        self.setObjectName("icon"); self.setIconSize(QSize(20, 20)); self.setCursor(Qt.PointingHandCursor)
        self.what = what
        self.moves = []
        if move:
            self.moves = [icon_button("move-top.svg", "Move the selected to the top (Ctrl+Shift+Up)", lambda: move(TOP)),
                          icon_button("move-up.svg", "Move the selected up (Ctrl+Up)", lambda: move(-1)),
                          icon_button("move-down.svg", "Move the selected down (Ctrl+Down)", lambda: move(1)),
                          icon_button("move-bottom.svg", "Move the selected to the bottom (Ctrl+Shift+Down)", lambda: move(BOTTOM))]
        self.extra = [icon_button("sort-az.svg", "Sort by name (A-Z, numbers in order)", sort)] if sort else []
        self.set_selected(False)

    def set_selected(self, sel):
        self.selected = sel
        self.setIcon(QIcon(os.path.join(ICONS, "trash-gray.svg" if sel else "trash-red.svg")))
        self.setToolTip(f"Remove the selected {self.what}" if sel else f"Remove all {self.what}")
        for b in self.moves:
            b.setVisible(sel)

    def setVisible(self, v):
        super().setVisible(v)
        for b in self.extra:
            b.setVisible(v)
        for b in self.moves:
            b.setVisible(v and self.selected)

    def row(self):
        h = QHBoxLayout(); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(2)
        for b in self.extra + self.moves + [self]:
            h.addWidget(b)
        h.addStretch(1)
        return h


def _shortcut(widget, seq, fn):
    """A key for one widget. Several lists share the same keys, which Qt can report as
    ambiguous: the list that has the focus acts either way."""
    sc = QShortcut(QKeySequence(seq), widget, context=Qt.WidgetWithChildrenShortcut)

    def run():
        f = QApplication.focusWidget()
        if f is widget or (f is not None and widget.isAncestorOf(f)):
            fn()
    sc.activated.connect(run)
    sc.activatedAmbiguously.connect(run)
    return sc


def on_move(widget, fn):
    """Ctrl+Up / Ctrl+Down while the widget has focus: fn(-1) / fn(1); with Shift: to the top / bottom."""
    _shortcut(widget, Qt.CTRL | Qt.Key_Up, lambda: fn(-1))
    _shortcut(widget, Qt.CTRL | Qt.Key_Down, lambda: fn(1))
    _shortcut(widget, Qt.CTRL | Qt.SHIFT | Qt.Key_Up, lambda: fn(TOP))
    _shortcut(widget, Qt.CTRL | Qt.SHIFT | Qt.Key_Down, lambda: fn(BOTTOM))


def column_only(table, col):
    """Keep the selection to one column: a click anywhere in a row selects that row's cell there."""
    from PySide6.QtCore import QItemSelection, QItemSelectionModel
    if getattr(table, "_fixing", False):
        return
    sm = table.selectionModel()
    idx = sm.selectedIndexes()
    if all(i.column() == col for i in idx):
        return
    rows = sorted({i.row() for i in idx})
    sel = QItemSelection()
    cur = table.currentIndex()
    if cur.isValid() and cur.column() != col:        # the focus frame follows to that column
        sm.setCurrentIndex(table.model().index(cur.row(), col), QItemSelectionModel.NoUpdate)
    for r in rows:
        ix = table.model().index(r, col)
        sel.select(ix, ix)
    table._fixing = True
    try:
        sm.select(sel, QItemSelectionModel.ClearAndSelect)
    finally:
        table._fixing = False
    table.itemSelectionChanged.emit()


def select_rows(view, rows):
    from PySide6.QtCore import QItemSelectionModel
    sm = view.selectionModel(); sm.clearSelection()
    for r in rows:
        sm.select(view.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    if rows:
        view.scrollTo(view.model().index(rows[0], 0))


def on_delete(widget, fn):
    """Delete or Backspace while the widget has focus calls fn (removes the selected rows)."""
    for key in (Qt.Key_Delete, Qt.Key_Backspace):
        _shortcut(widget, key, fn)


def cell(text, color=None, tip=None):
    it = QTableWidgetItem(text)
    if color is not None:
        it.setForeground(color)
    if tip:
        it.setToolTip(tip)
    return it


PCT = Qt.UserRole + 1      # item data: percent done (None = plain text, no bar)


class ProgressDelegate(QStyledItemDelegate):
    """A yellow bar filling the cell with "NN% · step" over it (like MKV Muxing Batch GUI)."""

    def paint(self, p, opt, idx):
        pct = idx.data(PCT)
        if pct is None:
            return super().paint(p, opt, idx)
        r = opt.rect.adjusted(4, 4, -4, -4)
        p.save(); p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen); p.setBrush(SURFACE2); p.drawRoundedRect(QRectF(r), 4, 4)
        fill = QRect(r.left(), r.top(), round(r.width() * max(0, min(100, pct)) / 100), r.height())
        fg = idx.data(Qt.ForegroundRole)
        bar = fg.color() if fg is not None and fg.color() == BAD else ACCENT
        p.setClipRect(fill); p.setBrush(bar); p.drawRoundedRect(QRectF(r), 4, 4)
        text = idx.data(Qt.DisplayRole) or ""
        p.setClipRect(fill); p.setPen(ON_ACCENT); p.drawText(r, Qt.AlignCenter, text)
        p.setClipRect(QRect(fill.right() + 1, r.top(), r.right() - fill.right(), r.height()))
        p.setPen(TEXT); p.drawText(r, Qt.AlignCenter, text)
        p.restore()


SPANS = Qt.UserRole + 2      # item data: [(start, end)] fractions of the episode with dub audio


SEGINFO = Qt.UserRole + 3    # [(a, b, ref start s, ref end s, offset ms)] per dub segment


def _hms(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, sec = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{sec:06.3f}" if h else f"{int(m)}:{sec:06.3f}"


class TimelineDelegate(QStyledItemDelegate):
    """A black bar the length of the episode, yellow where the dub's audio is used. Hovering
    a section shows where it starts and ends and how far the dub was moved there."""

    def helpEvent(self, ev, view, opt, idx):
        from PySide6.QtWidgets import QToolTip
        if ev.type() != QEvent.ToolTip:
            return super().helpEvent(ev, view, opt, idx)
        r = QRectF(opt.rect.adjusted(4, 5, -4, -5))
        f = (ev.pos().x() - r.left()) / max(1.0, r.width())
        segs = sorted(idx.data(SEGINFO) or [])
        text = idx.data(Qt.UserRole + 4) or ""
        for k, (a, b, t0, t1, off) in enumerate(segs):
            if a <= f <= b:
                moved = ""
                if k:
                    moved = f"\nchange from the previous section: {off - segs[k - 1][4]:+,.0f} ms"
                text = (f"Section {k + 1} of {len(segs)}\nstart {_hms(t0)}   end {_hms(t1)}\n"
                        f"dub moved {off:+,.0f} ms" + moved)
                break
        else:
            if segs and 0 <= f <= 1:
                prev = [s_ for s_ in segs if s_[1] < f]
                nxt = [s_ for s_ in segs if s_[0] > f]
                t0 = prev[-1][3] if prev else 0.0
                t1 = nxt[0][2] if nxt else (idx.data(Qt.UserRole + 5) or 0.0)
                text = f"no dub audio\n{_hms(t0)} – {_hms(t1)}" if nxt or prev else text
        QToolTip.showText(ev.globalPos(), text, view)
        return True

    def paint(self, p, opt, idx):
        r = QRectF(opt.rect.adjusted(4, 5, -4, -5))
        p.save()
        p.fillRect(r, QColor("#000000"))
        px = 1.0 / max(1.0, r.width())            # spans less than a pixel apart join up
        merged = []
        for a, b in sorted(idx.data(SPANS) or []):
            if merged and a - merged[-1][1] < px:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        for a, b in merged:
            x0 = r.left() + a * r.width(); x1 = r.left() + b * r.width()
            p.fillRect(QRectF(x0, r.top(), max(1.0, x1 - x0), r.height()), ACCENT)
        # a black dotted line where one dub segment ends and the next starts: the dub was cut
        # there, even when no audio is missing
        spans = sorted(idx.data(SPANS) or [])
        pen = QPen(QColor("#000000"), 1.5, Qt.CustomDashLine); pen.setDashPattern([2, 2])
        p.setPen(pen)
        for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
            if a2 - b1 < px:
                x = r.left() + a2 * r.width()
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.restore()


def bar_cell(pct, text, color=None):
    it = cell(text, color); it.setData(PCT, pct)
    return it


# ---------------------------------------------------------------- plots
class DetailView(QWidget):
    """Timeline of one dub (dub on top, Japanese below) and its residual offsets."""

    def __init__(self):
        super().__init__()
        self.r = None
        self.setMinimumHeight(220)

    def show_report(self, r):
        self.r = r
        self.update()

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), SURFACE)
        r = self.r
        if not r or "mapping" not in r:
            p.setPen(MUTED)
            p.drawText(self.rect(), Qt.AlignCenter, "Select a finished episode and dub")
            return
        m = r["mapping"]
        W, H = self.width(), self.height()
        L, R = 80, 16
        total = max(m["ref_duration"], m["dub_duration"]) or 1
        x = lambda t: L + (W - L - R) * t / total
        f = QFont(); f.setPointSize(9); p.setFont(f)
        yd, yr, bh = 34, 96, 14
        p.setPen(MUTED)
        p.drawText(10, yd + 11, "Dub"); p.drawText(10, yr + 11, "Japanese")
        p.fillRect(QRectF(x(0), yd, x(m["dub_duration"]) - x(0), bh), SURFACE2)
        p.fillRect(QRectF(x(0), yr, x(m["ref_duration"]) - x(0), bh), SURFACE2)
        for i, s in enumerate(m["segments"]):
            c = SEG[i % len(SEG)]; fill = QColor(c); fill.setAlpha(55)
            p.setPen(Qt.NoPen); p.setBrush(fill)
            p.drawPolygon(QPolygonF([QPointF(x(s["dub_start"]), yd + bh), QPointF(x(s["dub_end"]), yd + bh),
                                     QPointF(x(s["ref_end"]), yr), QPointF(x(s["ref_start"]), yr)]))
            p.fillRect(QRectF(x(s["dub_start"]), yd, max(1, x(s["dub_end"]) - x(s["dub_start"])), bh), c)
            p.fillRect(QRectF(x(s["ref_start"]), yr, max(1, x(s["ref_end"]) - x(s["ref_start"])), bh), c)
        p.setPen(TEXT)
        v = r.get("verify", {})
        head = f"{len(m['segments'])} segments · speed ×{m['speed']:.5f}"
        if "max_ms" in v:
            head += f" · residual median {v['median_ms']:.0f} ms, max {v['max_ms']:.0f} ms over {v['reliable']} windows"
        p.drawText(QRectF(L, 8, W - L - R, 18), Qt.AlignLeft, head)
        # residual strip
        top, bot = 132, H - 22
        mid = (top + bot) / 2
        lim = 100.0
        yv = lambda ms: mid - (bot - top) / 2 * max(-lim, min(lim, ms)) / lim
        band = QColor(OK); band.setAlpha(30)
        p.fillRect(QRectF(L, yv(50), W - L - R, yv(-50) - yv(50)), band)
        p.setPen(QPen(BORDER, 1)); p.drawLine(QPointF(L, mid), QPointF(W - R, mid))
        p.setPen(MUTED); p.drawText(QRectF(0, mid - 8, L - 8, 16), Qt.AlignRight, "±50 ms")
        for c in r.get("curve", []):
            t, lag, _, ok = c
            col = (OK if abs(lag) * 1000 <= 50 else BAD) if ok else BORDER
            p.setPen(Qt.NoPen); p.setBrush(col)
            p.drawEllipse(QPointF(x(t), yv(lag * 1000)), 2.4 if ok else 1.5, 2.4 if ok else 1.5)
        for cut in r.get("cuts", []):
            p.setPen(QPen(BAD if cut.get("fail") else MUTED, 1, Qt.DashLine))
            p.drawLine(QPointF(x(cut["t"]), top), QPointF(x(cut["t"]), bot))
        p.setPen(MUTED)
        step = 300 if total > 1800 else 120
        t = 0
        while t <= total:
            p.drawText(QRectF(x(t) - 25, H - 18, 50, 14), Qt.AlignCenter, mmss(t)); t += step


def check_text(rep):
    """Readable subtitle/audio check of one finished item (its report.json)."""
    from .subqa import short
    out = []
    if rep.get("dropped"):
        out += [f"[{rep['dropped']['dub']}] removed: {rep['dropped']['reason']}", ""]
    if rep.get("cross_dub"):
        out += ["dub agreement: " + ", ".join(f"{k} {v:.0%}" for k, v in rep["cross_dub"].items()), ""]
    for k, d in rep.get("dubs", {}).items():
        q = d.get("qa") or {}
        out.append(f"[{k}] {short(q)}")
        for a, b in q.get("holes", []):
            out.append(f"    no dub audio {mmss(a)}–{mmss(b)} ({b - a:.0f} s)")
        if q.get("bad_lines"):
            out.append(f"    {q.get('bad_count', len(q['bad_lines']))} lines not heard in the audio, e.g.:")
            for x in q["bad_lines"][:25]:
                out.append(f"    {mmss(x['t'])}  {x['text']}    (heard: {x['heard'] or '—'})")
        out.append("")
    return "\n".join(out) or "No check data (synced before checks existed: sync again)."


# ---------------------------------------------------------------- worker
class Worker(QThread):
    """Runs the selected jobs in several processes at once (dubsync.parallel): burned-in
    subtitle extractions first, and each episode's sync as soon as its subtitles exist.
    workers 0 = as many as CPU and memory allow."""
    progress = Signal(int, str)
    done = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(self, jobs, hardsub_dir, hardsub_engine, workers=0):
        super().__init__()
        self.jobs, self.hardsub_dir, self.engine = jobs, hardsub_dir, hardsub_engine
        self.workers = workers
        self.stop = False

    def run(self):
        import concurrent.futures as cf
        import multiprocessing as mp
        import queue as _queue
        from . import parallel
        n = self.workers or parallel.auto_workers()
        self.progress.emit(-1, f"{n} episodes at once")
        mgr = mp.Manager()
        q = mgr.Queue()
        pool = cf.ProcessPoolExecutor(n)
        futs, waiting = {}, {}
        try:
            for row, job in self.jobs:
                deps = set()
                for d in job.dubs:
                    for path, sp in zip(d.paths, d.sub_paths):
                        if sp and sp.lower().endswith(".srt") and sp.startswith(self.hardsub_dir) and not os.path.exists(sp):
                            f = pool.submit(parallel.extract_job, row, path, sp, self.engine, APP_DIR, q)
                            futs[f] = ("extract", row)
                            deps.add(f)
                waiting[row] = (job, deps)

            def submit_ready():
                for row, (job, deps) in list(waiting.items()):
                    if self.stop:
                        return
                    if all(f.done() for f in deps):
                        del waiting[row]
                        bad = [f.exception() for f in deps if f.exception()]
                        if bad:
                            self.failed.emit(row, f"subtitle extraction failed: {bad[0]!r}")
                            continue
                        futs[pool.submit(parallel.sync_job, row, job, q)] = ("sync", row)

            submit_ready()
            while futs or (waiting and not self.stop):
                try:
                    while True:
                        _, row, msg = q.get_nowait()
                        self.progress.emit(row, msg)
                except _queue.Empty:
                    pass
                for f in [f for f in futs if f.done()]:
                    kind, row = futs.pop(f)
                    if f.cancelled():
                        continue
                    if f.exception():
                        ex = f.exception()
                        self.failed.emit(row, f"{ex!r}")
                    elif kind == "sync":
                        self.done.emit(row, f.result()[1])
                if self.stop:
                    # stop now: every worker process and what it started (ffmpeg, mkvmerge) ends
                    waiting.clear()
                    running = {row for kind, row in futs.values()}
                    for f in futs:
                        f.cancel()
                    _kill_trees([p.pid for p in (pool._processes or {}).values()])
                    for row in sorted(running):
                        self.failed.emit(row, "stopped")
                    self._remove_partial([job for row, job in self.jobs if row in running])
                    futs.clear()
                    break
                submit_ready()
                self.msleep(200)
        finally:
            try:
                pool.shutdown(wait=not self.stop, cancel_futures=True)
            except Exception:
                pass
            try:
                mgr.shutdown()
            except Exception:
                pass

    @staticmethod
    def _remove_partial(jobs):
        """Half-written outputs of stopped episodes."""
        for job in jobs:
            for name in (job.name + ".mkv.part", job.name + ".dubsync-tmp.mkv", job.name + ".dubsync-tmp.mkv.part"):
                p = os.path.join(job.out_dir, name)
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass


def _kill_trees(pids):
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
            else:
                os.kill(pid, 9)
        except OSError:
            pass


class Bg(QThread):
    """Runs fn() off the UI thread; done(result) arrives on the UI thread."""
    done = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            res = self.fn()
        except Exception as ex:          # shown, never lost silently
            res = ex
        self.done.emit(res)


class ProbeWorker(QThread):
    """Reads the audio (or subtitle) tracks of dub files in the background (ffprobe)."""
    probed = Signal(str, list)

    def __init__(self, paths, fn=audio_tracks):
        super().__init__()
        self.paths, self.fn = list(paths), fn

    def run(self):
        for p in self.paths:
            res = self.fn(p)
            try:
                self.probed.emit(p, res)
            except (RuntimeError, TypeError):      # the window closed meanwhile
                return


class NoFocusDelegate(QStyledItemDelegate):
    """No frame around the clicked cell: the whole row is the selection."""

    def paint(self, p, opt, idx):
        opt.state &= ~QStyle.State_HasFocus
        super().paint(p, opt, idx)


class MultiCheck(QObject):
    """Clicking a checkbox in one of several selected rows sets that column's box in all of
    them (the selection stays), as in the Sync & Mux list."""

    def __init__(self, table_, cols, after=None):
        super().__init__(table_)
        self.t, self.cols, self.after = table_, set(cols), after
        table_.viewport().installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            idx = self.t.indexAt(ev.position().toPoint())
            sel = sorted({i.row() for i in self.t.selectionModel().selectedIndexes()})
            if idx.isValid() and idx.column() in self.cols and idx.row() in sel and len(sel) > 1:
                it = self.t.item(idx.row(), idx.column())
                if it is None or not (it.flags() & Qt.ItemIsUserCheckable):
                    return False
                state = Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked
                self.t.blockSignals(True)
                for r in sel:
                    x = self.t.item(r, idx.column())
                    if x is not None and x.flags() & Qt.ItemIsUserCheckable:
                        x.setCheckState(state)
                self.t.blockSignals(False)
                self.t.viewport().update()
                if self.after:
                    self.after()
                return True
        return False


def mkv_tracks(path):
    r = subprocess.run(["mkvmerge", "-J", path], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (json.loads(r.stdout or "{}").get("tracks") or []) if r.returncode in (0, 1) else []


# ---------------------------------------------------------------- main window
class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DubSync")
        self.resize(1320, 880)
        self.p = Project.load(STATE) if os.path.exists(STATE) else Project()
        self.rows = []
        self.reports = {}
        self.worker = None
        self.track_cache, self.probing, self.probe_workers = {}, set(), []
        self.sub_cache, self.sub_probing = {}, set()
        self._sub_timer = QTimer(self); self._sub_timer.setSingleShot(True)
        self._sub_timer.timeout.connect(lambda: self._fill_sub_embed())
        self.run_dubs = {}
        self.sizes, self.queue_dirty = {}, False
        self.report_cache, self.bg_threads, self.busy, self.gen = {}, [], {}, 0
        self._match_timer = QTimer(self); self._match_timer.setSingleShot(True)
        self._match_timer.timeout.connect(lambda: self.fill_match())

        root = QWidget(); self.setCentralWidget(root)
        v = QVBoxLayout(root); v.setContentsMargins(18, 14, 18, 14); v.setSpacing(12)
        # header
        head = QHBoxLayout()
        title = QLabel("DubSync"); title.setObjectName("title")
        self.busy_label = QLabel(""); self.busy_label.setObjectName("muted")
        head.addWidget(title); head.addSpacing(16); head.addWidget(self.busy_label); head.addStretch(1)
        v.addLayout(head)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_reference(), "Reference Video")
        self.tabs.addTab(self._tab_dubs(), "Dub Video/Audio")
        self.tabs.addTab(self._tab_subs(), "Subtitles")
        self.tabs.addTab(self._tab_tracks(), "Manage Tracks")
        self.tabs.addTab(self._tab_run(), "Sync && Mux")
        self.tabs.currentChanged.connect(lambda i: self._show_queue() if self.tabs.widget(i) is self.run_page else
                                         (self.load_tracks() if self.tabs.widget(i) is self.tracks_page else None))
        v.addWidget(self.tabs, 1)
        self._load_dub(0)
        self.refresh_all()

    # ---------------- Reference video
    def _tab_reference(self):
        w = DropPage(); w.dropped.connect(self._ref_dropped); v = QVBoxLayout(w); v.setContentsMargins(0, 12, 0, 0)
        self.ref_bar = FolderBar("Reference video", where=self._ref_open_dir, where_first=True); self.ref_bar.set(self.p.ref_folder)
        self.ref_bar.changed.connect(lambda t: (setattr(self.p, "ref_folder", t), setattr(self.p, "ref_skip", []), setattr(self.p, "ref_order", []),
                                               self.refresh_all()))
        hint = QLabel("The release whose video, audio and subtitles are kept; dubs are synced onto its "
                      "timeline."); hint.setObjectName("muted"); hint.setWordWrap(True)
        self.ref_table = table(["Episode", "File", "Size"], stretch=(1,))
        on_move(self.ref_table, self._ref_move)
        on_delete(self.ref_table, lambda: self._remove_refs(self._sel_rows(self.ref_table)))
        self.ref_clear = ClearButton("reference files", move=self._ref_move, sort=self._ref_sort); self.ref_clear.clicked.connect(self._ref_trash)
        self.ref_table.itemSelectionChanged.connect(lambda: self.ref_clear.set_selected(bool(self.ref_table.selectedItems())))
        v.addWidget(card(self.ref_bar, hint)); v.addLayout(self.ref_clear.row()); v.addWidget(self.ref_table, 1)
        return w

    # ---------------- Dubs
    def _tab_dubs(self):
        w = DropPage(); w.dropped.connect(self._dub_dropped)
        v = QVBoxLayout(w); v.setContentsMargins(0, 12, 0, 0)
        top = QHBoxLayout()
        self.dub_pick = TrackCombo()
        self.dub_pick.currentIndexChanged.connect(lambda i: self._load_dub(i) if i < self.dub_pick.n_tracks() else None)
        self.dub_pick.addRequested.connect(self.add_dub)
        self.dub_trash = QPushButton(); self.dub_trash.setObjectName("icon")
        self.dub_trash.setIcon(QIcon(os.path.join(ICONS, "trash.svg"))); self.dub_trash.setToolTip("Remove this track")
        self.dub_trash.clicked.connect(lambda: self.remove_dub(self.dub_pick.currentIndex()))
        top.addWidget(self.dub_pick); top.addWidget(self.dub_trash); top.addStretch(1)
        self.dub_bar = FolderBar("Dub audio / video", where=self._first_dub_dir)
        self.dub_bar.changed.connect(lambda t: self._dub_set("folder", t, rescan=True))
        self.track_name = QLineEdit()
        self.track_name.setPlaceholderText("Enter a track name")
        self.track_name.editingFinished.connect(lambda: self._dub_set("name", self.track_name.text()))
        self.dub_clear = ClearButton("dub files", move=self._dub_move, sort=self._dub_sort); self.dub_clear.clicked.connect(self._dub_trash)
        name_row = QHBoxLayout(); nl = QLabel("Track name"); nl.setMinimumWidth(150)
        name_row.addWidget(nl); name_row.addWidget(self.track_name, 1)
        code_link = QLabel(f'<a href="{TABLE_URL}" style="color:{ACCENT.name()}">Code</a>')
        code_link.setOpenExternalLinks(True); code_link.setToolTip("ISO 639-3 language codes (opens the table)")
        self.lang = QLineEdit(); self.lang.setMaximumWidth(90); self.lang.setPlaceholderText("e.g. cmn")
        self.lang.editingFinished.connect(self._code_typed)
        self.lang_box = LanguageBox(); self.lang_box.setMinimumWidth(320)
        self.lang_box.picked.connect(self._set_language)
        self.stream = QSpinBox(); self.stream.setRange(1, 32); self.stream.setPrefix("Track ")
        self.stream.valueChanged.connect(lambda x: (self._dub_set("stream", x - 1), self.fill_match()))
        self.audio_mode = QComboBox(); self.audio_mode.addItems(["Language Code", "Audio Track"])
        self.audio_mode.currentIndexChanged.connect(self._audio_mode)
        self.default = QCheckBox("Default track"); self.default.toggled.connect(lambda b: self._dub_set("default", b))
        self.lang_group = QWidget(); lg = QHBoxLayout(self.lang_group); lg.setContentsMargins(0, 0, 0, 0)
        for wdg in (code_link, self.lang, self.lang_box):
            lg.addWidget(wdg)
        lrow = QHBoxLayout(); al = QLabel("Audio"); al.setMinimumWidth(150)
        for wdg in (al, self.audio_mode, self.lang_group, self.stream):
            lrow.addWidget(wdg)
        lrow.addSpacing(18); lrow.addWidget(self.default); lrow.addStretch(1)
        self.match = table(["Episode", "Reference file", "Dub file(s)", "Audio track used"], stretch=(1, 2, 3))
        drop_hint = QLabel("Dropped dub files are added in name order after the current dub files; the language is read "
                           "from the first file's first audio track. Files without a matching audio track are shown in red.")
        drop_hint.setObjectName("muted"); drop_hint.setWordWrap(True)
        # only the dub file column is highlighted: that is what moves and is removed
        self.match.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.match.itemSelectionChanged.connect(lambda: column_only(self.match, 2))
        on_delete(self.match, self._remove_dub_files)
        on_move(self.match, self._dub_move)
        self.match.itemSelectionChanged.connect(lambda: self.dub_clear.set_selected(bool(self.match.selectedItems())))
        v.addLayout(top); v.addWidget(card(self.dub_bar, name_row, lrow, drop_hint)); v.addLayout(self.dub_clear.row()); v.addWidget(self.match, 1)
        return w

    # ---------------- Subtitles
    def _tab_subs(self):
        w = DropPage(); w.dropped.connect(self._subs_dropped); v = QVBoxLayout(w); v.setContentsMargins(0, 12, 0, 0)
        top = QHBoxLayout()
        self.sub_dub = TrackCombo()            # same tracks as the dub tab, "+ Add track" at the end
        self.sub_dub.currentIndexChanged.connect(
            lambda i: self.dub_pick.setCurrentIndex(i) if 0 <= i < self.sub_dub.n_tracks() else None)
        self.sub_dub.addRequested.connect(lambda: (self.add_dub(), self.tabs.setCurrentIndex(2)))
        top.addWidget(self.sub_dub); top.addStretch(1)
        hint = QLabel("Each track can carry its own subtitles. A track with dub audio follows that dub's "
                      "sync and is checked against a Whisper transcript; a track with no dub audio "
                      "(subtitles only) is taken as timed to the reference and written as it is, its "
                      "files lined up with the episodes by number.")
        hint.setObjectName("muted"); hint.setWordWrap(True)
        g = QGridLayout(); g.setHorizontalSpacing(12)
        self.sub_mode = QComboBox(); self.sub_mode.addItems([x[1] for x in SUB_MODES])
        self.sub_mode.currentIndexChanged.connect(self._sub_mode)
        self.sub_name = QLineEdit(); self.sub_name.editingFinished.connect(lambda: self._sub_set("sub_name", self.sub_name.text()))
        # embedded: like the dub's audio, by language code or by track number
        self.sub_sel = QComboBox(); self.sub_sel.addItems(["Language Code", "Subtitle Track"])
        self.sub_sel.currentIndexChanged.connect(self._sub_select)
        sub_link = QLabel(f'<a href="{TABLE_URL}" style="color:{ACCENT.name()}">Code</a>')
        sub_link.setOpenExternalLinks(True); sub_link.setToolTip("ISO 639-3 language codes (opens the table)")
        self.sub_code = QLineEdit(); self.sub_code.setMaximumWidth(90); self.sub_code.setPlaceholderText("e.g. cmn")
        self.sub_code.editingFinished.connect(self._sub_code_typed)
        self.sub_lang_box = LanguageBox(); self.sub_lang_box.setMinimumWidth(320)
        self.sub_lang_box.picked.connect(self._sub_language)
        self.sub_lang_group = QWidget(); sg = QHBoxLayout(self.sub_lang_group); sg.setContentsMargins(0, 0, 0, 0)
        for wdg in (sub_link, self.sub_code, self.sub_lang_box):
            sg.addWidget(wdg)
        sg.addStretch(1)
        self.sub_stream = QSpinBox(); self.sub_stream.setRange(1, 32); self.sub_stream.setPrefix("Track ")
        self.sub_stream.valueChanged.connect(lambda x: (self._sub_set("sub_stream", x - 1), self._fill_sub_embed()))
        self.sub_emb = QWidget(); eh = QHBoxLayout(self.sub_emb); eh.setContentsMargins(0, 0, 0, 0)
        self.sub_emb.setObjectName("emb"); self.sub_emb.setStyleSheet("QWidget#emb { background: transparent; }")
        for wdg in (self.sub_sel, self.sub_stream):
            eh.addWidget(wdg)
        eh.addStretch(1)
        self.whisper = QCheckBox("Adjust timings using auto-generated subtitles (Whisper)"); self.whisper.toggled.connect(lambda b: self._sub_set("whisper", b))
        self.sub_separate = QCheckBox("Save subtitles separately")
        self.sub_separate.setToolTip("Also save the synced subtitle file beside the output video "
                                     "(off: only the video, with the subtitles inside)")
        self.sub_separate.toggled.connect(lambda b: self._sub_set("sub_separate", b))
        self.sub_emb_label = QLabel("Embedded")
        for r_, (lab, wid) in enumerate((("Source", self.sub_mode), ("Track name", self.sub_name),
                                         ("Language", self.sub_lang_group),
                                         (self.sub_emb_label, self.sub_emb))):
            g.addWidget(lab if isinstance(lab, QLabel) else QLabel(lab), r_, 0); g.addWidget(wid, r_, 1)
        chk_row = QHBoxLayout(); chk_row.addWidget(self.whisper); chk_row.addSpacing(18)
        chk_row.addWidget(self.sub_separate); chk_row.addSpacing(18)
        self.to_srt = QCheckBox("Convert all subtitles to SRT"); self.to_srt.setChecked(self.p.subs_to_srt)
        self.to_srt.setToolTip("Every text subtitle in the output (the dubs' and the reference's own ASS) "
                               "becomes SRT; picture subtitles (PGS) stay as they are")
        self.to_srt.toggled.connect(lambda b: (setattr(self.p, "subs_to_srt", b), self._save()))
        chk_row.addWidget(self.to_srt); chk_row.addStretch(1)
        g.addLayout(chk_row, 4, 1)
        g.setColumnStretch(1, 1)
        # folder mode: dub files on the left, the subtitle files lined up against them on the right
        self.sub_panel = QWidget(); ph = QHBoxLayout(self.sub_panel); ph.setContentsMargins(0, 0, 0, 0)
        lv = QVBoxLayout(); self.sub_left_label = QLabel("Dub files"); lv.addWidget(self.sub_left_label)
        self.sub_left = QListWidget(); self.sub_left.setSelectionMode(QAbstractItemView.NoSelection)
        lv.addWidget(self.sub_left)
        rv = QVBoxLayout(); rv.addWidget(QLabel("Subtitle files (drop files here; drag to reorder; Delete removes)"))
        self.sub_right = DropList(); self.sub_right.changed.connect(self._sub_files_changed)
        self.sub_clear = ClearButton("subtitle files", move=self._sub_move, sort=self._sub_sort); self.sub_clear.clicked.connect(self._sub_trash)
        bar = QWidget(); bar.setLayout(self.sub_clear.row())
        rv.addWidget(bar); rv.addWidget(self.sub_right)
        pad = QWidget(); pad.setFixedHeight(bar.sizeHint().height())    # keeps the left list level with the right one
        bar.setFixedHeight(bar.sizeHint().height())
        lv.insertWidget(1, pad)
        # the two lists scroll together so each row stays beside its dub file
        self.sub_left.verticalScrollBar().valueChanged.connect(self.sub_right.verticalScrollBar().setValue)
        self.sub_right.verticalScrollBar().valueChanged.connect(self.sub_left.verticalScrollBar().setValue)
        bv = QVBoxLayout(); bv.addSpacing(24)
        for text, fn in (("Add files…", self._sub_add_files), ("Add folder…", self._sub_add_folder),
                         ("Up", lambda: self._sub_move(-1)), ("Down", lambda: self._sub_move(1)),
                         ("Remove", self._sub_remove), ("Clear", self._sub_clear)):
            b_ = QPushButton(text); b_.clicked.connect(fn); bv.addWidget(b_)
        bv.addStretch(1)
        ph.addLayout(lv, 1); ph.addLayout(rv, 1); ph.addLayout(bv)
        on_move(self.sub_right, self._sub_move)
        self.sub_right.itemSelectionChanged.connect(lambda: self.sub_clear.set_selected(bool(self.sub_right.selectedItems())))
        self.sub_embed = table(["Episode", "Dub file", "Subtitle track used"], stretch=(1, 2))
        v.addLayout(top); v.addWidget(card(hint, g)); v.addWidget(self.sub_panel, 1); v.addWidget(self.sub_embed, 1)
        v.addStretch(0)      # keeps the settings at the top while the file lists are hidden
        return w

    # ---------------- Manage Tracks: every output track, in output order
    def _tab_tracks(self):
        w = self.tracks_page = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(0, 12, 0, 0)
        hint = QLabel("The output's audio and subtitle tracks: the reference's own and the dubs'. Only ticked "
                      "tracks are written, in this order. Reference tracks are matched by track number in "
                      "every file (as listed for the first one).")
        hint.setObjectName("muted"); hint.setWordWrap(True)
        v.addWidget(card(hint))
        h = QHBoxLayout()
        self.trk = {}
        for kind, title in (("audio", "Audio"), ("subtitles", "Subtitles")):
            col = QVBoxLayout()
            lab = QLabel(title); lab.setStyleSheet("font-weight: 600;")
            t = table(["", "Source", "Track"], stretch=(2,))
            t.setItemDelegate(NoFocusDelegate(t))
            btns = [icon_button("move-top.svg", "Move to the top (Ctrl+Shift+Up)", lambda _=0, k=kind: self._trk_move(k, TOP)),
                    icon_button("move-up.svg", "Move up (Ctrl+Up)", lambda _=0, k=kind: self._trk_move(k, -1)),
                    icon_button("move-down.svg", "Move down (Ctrl+Down)", lambda _=0, k=kind: self._trk_move(k, 1)),
                    icon_button("move-bottom.svg", "Move to the bottom (Ctrl+Shift+Down)", lambda _=0, k=kind: self._trk_move(k, BOTTOM))]
            bar = QWidget(); bl = QHBoxLayout(bar); bl.setContentsMargins(0, 0, 0, 0); bl.setSpacing(2)
            for b_ in btns:
                bl.addWidget(b_); b_.setVisible(False)
            bl.addStretch(1); bar.setFixedHeight(btns[0].sizeHint().height())
            t.itemSelectionChanged.connect(lambda t=t, btns=btns: [b_.setVisible(bool(t.selectedItems())) for b_ in btns])
            t.itemChanged.connect(lambda it, k=kind: self._trk_ticked(k) if it.column() == 0 else None)
            on_move(t, lambda step, k=kind: self._trk_move(k, step))
            self.trk[kind] = {"table": t, "multi": MultiCheck(t, (0,), after=lambda k=kind: self._trk_ticked(k))}
            col.addWidget(lab); col.addWidget(bar); col.addWidget(t, 1)
            h.addLayout(col, 1)
        v.addLayout(h, 1)
        self.ref_tracks, self.ref_tracks_of = [], None
        return w

    def load_tracks(self):
        """The first reference file's tracks (read in the background), then the lists."""
        f = self.rows[0]["ref"] if self.rows else None
        if f == self.ref_tracks_of:
            return self.fill_tracks()

        def got(tracks):
            self.ref_tracks, self.ref_tracks_of = tracks, f
            self.fill_tracks()
        self.bg("tracks-ref", "Reading tracks", (lambda: mkv_tracks(f)) if f else (lambda: []), got)

    def _trk_entries(self, kind):
        """[(key, source, text)] available now: the dubs', then the reference's."""
        out = []
        for k, d in enumerate(self.p.dubs):
            if kind == "audio":
                if not Project.has_audio(d, self.rows):
                    continue                  # a track of subtitles only: no audio to write
                out.append((Project.dub_key(d), f"Dub · Track {k + 1}",
                            " · ".join(x for x in (f"{lang_name(d.lang)} ({d.lang})" if d.lang else "",
                                                   d.name or "name of the dub's track") if x)))
            elif d.sub_mode != "none":
                out.append((Project.dub_key(d), f"Dub · Track {k + 1}",
                            " · ".join(x for x in (d.sub_name, "subtitles") if x)))
        for t in self.ref_tracks:
            if t["type"] == kind:
                pr = t["properties"]
                out.append((f"ref:{t['id']}", f"Reference #{t['id']}",
                            " · ".join(x for x in (pr.get("language") or "und", pr.get("track_name") or "", t["codec"]) if x)))
        return out

    def _trk_list(self, kind):
        """Saved order merged with what is there now: [{"key", "on", "source", "text"}],
        enabled first. New tracks are enabled, after the enabled ones."""
        avail = {k: (src, txt) for k, src, txt in self._trk_entries(kind)}
        saved = [e for e in self.p.track_layout.get(kind, []) if e["key"] in avail]
        known = {e["key"] for e in saved}
        new = [{"key": k, "on": True} for k, _, _ in self._trk_entries(kind) if k not in known]
        lst = [e for e in saved if e.get("on", True)] + new + [e for e in saved if not e.get("on", True)]
        return [dict(e, source=avail[e["key"]][0], text=avail[e["key"]][1]) for e in lst]

    def fill_tracks(self, keep_sel=None):
        if not hasattr(self, "trk"):
            return
        for kind, box in self.trk.items():
            t = box["table"]
            lst = self._trk_list(kind)
            box["list"] = lst
            t.blockSignals(True)
            t.setRowCount(len(lst))
            for i, e in enumerate(lst):
                chk = QTableWidgetItem(); chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk.setCheckState(Qt.Checked if e["on"] else Qt.Unchecked); t.setItem(i, 0, chk)
                t.setItem(i, 1, cell(e["source"], None if e["on"] else MUTED))
                t.setItem(i, 2, cell(e["text"], None if e["on"] else MUTED, e["key"]))
            t.blockSignals(False)
            if keep_sel and kind in keep_sel:
                select_rows(t, [i for i, e in enumerate(lst) if e["key"] in keep_sel[kind]])

    def _trk_store(self, kind, lst):
        """Save the order (enabled first) and redraw, keeping the selection."""
        t = self.trk[kind]["table"]
        sel = {lst[i]["key"] for i in self._sel_rows(t) if i < len(lst)}
        lst = [e for e in lst if e["on"]] + [e for e in lst if not e["on"]]
        for k in ("audio", "subtitles"):                 # both lists are saved once arranged
            if k not in self.p.track_layout:
                self.p.track_layout[k] = [{"key": e["key"], "on": e["on"]} for e in self.trk[k].get("list", [])]
        self.p.track_layout[kind] = [{"key": e["key"], "on": e["on"]} for e in lst]
        self._save()
        self.fill_tracks(keep_sel={kind: sel})

    def _trk_ticked(self, kind):
        t, lst = self.trk[kind]["table"], self.trk[kind].get("list", [])
        for i, e in enumerate(lst):
            e["on"] = t.item(i, 0).checkState() == Qt.Checked
        self._trk_store(kind, lst)

    def _trk_move(self, kind, step):
        t, lst = self.trk[kind]["table"], self.trk[kind].get("list", [])
        new, rows = move_block(lst, self._sel_rows(t), step)
        sel = {new[r]["key"] for r in rows}
        self._trk_store(kind, new)
        select_rows(t, [i for i, e in enumerate(self.trk[kind]["list"]) if e["key"] in sel])

    # ---------------- Sync & Mux
    def _tab_run(self):
        w = self.run_page = DropPage(); w.dropped.connect(lambda ps: self._folder_dropped(ps, self.out_bar)); v = QVBoxLayout(w); v.setContentsMargins(0, 12, 0, 0)
        self.out_bar = FolderBar("Output folder", "Same Directory, Overwrite Reference Files",
                                 where=self._first_ref_dir); self.out_bar.set(self.p.out_folder)
        self.out_bar.changed.connect(lambda t: (setattr(self.p, "out_folder", t), self._save()))
        g = QHBoxLayout()
        self.wmodel = QComboBox(); self.wmodel.addItems(["small", "medium"])
        self.wmodel.setCurrentText(self.p.whisper_model if self.p.whisper_model in ("small", "medium") else "small")
        self.wmodel.currentTextChanged.connect(self._opts)
        self.par = QCheckBox("Parallel processing"); self.par.setChecked(True)
        self.par.setToolTip("Process several episodes at once: as many as the CPU and free memory allow "
                            "(about 3.5 GB per episode). Off = one episode at a time.")
        g.addWidget(QLabel("Whisper Model")); g.addWidget(self.wmodel); g.addSpacing(18); g.addWidget(self.par); g.addStretch(1)
        self.queue = table(["", "Episode", "Progress", "Time"], stretch=(2,))
        self.queue.setItemDelegateForColumn(2, ProgressDelegate(self.queue))
        on_delete(self.queue, lambda: self._remove_refs(self._sel_rows(self.queue)))
        act = QHBoxLayout()
        self.run_b = QPushButton("Run All"); self.run_b.setObjectName("primary"); self.run_b.setMinimumWidth(120)
        self.run_b.setToolTip("Run All: every episode not done yet. Run Selected: the selected or ticked "
                              "episodes (again, if already done).")
        self.queue.itemSelectionChanged.connect(self._run_label)
        self.queue.itemChanged.connect(lambda it: self._run_label() if it.column() == 0 else None)
        # a tick on one of several selected rows ticks (or clears) all of them, keeping the selection
        self._queue_multi = MultiCheck(self.queue, (0,), after=self._run_label)
        self.run_b.clicked.connect(self.run_clicked)
        self.status = QLabel(""); self.status.setObjectName("muted")
        act.addWidget(self.status, 1); act.addWidget(self.run_b)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(5000)
        # Timeline: per episode, where the chosen dub track's audio is used (yellow) on the
        # reference timeline; black = no dub there (not synced, or cut)
        dt = QTabWidget(); dtw = QWidget(); dv = QVBoxLayout(dtw); dv.setContentsMargins(0, 8, 0, 0)
        self.tl_pick = QComboBox(); self.tl_pick.setMinimumWidth(200)
        self.tl_pick.currentIndexChanged.connect(lambda _: self.fill_timeline())
        dh = QHBoxLayout(); dh.addWidget(self.tl_pick); dh.addStretch(1)
        self.timeline = table(["Episode", "Dub audio on the reference timeline"], stretch=(1,))
        self.timeline.setItemDelegateForColumn(1, TimelineDelegate(self.timeline))
        self.timeline.setSelectionMode(QAbstractItemView.NoSelection)
        dv.addLayout(dh); dv.addWidget(self.timeline, 1)
        self.warnings = table(["Episode", "Track", "Why it needs a look"], stretch=(2,))
        self.warnings.setWordWrap(True)
        dt.addTab(dtw, "Timeline"); dt.addTab(self.warnings, "Warnings"); dt.addTab(self.log, "Log")
        self.bottom_tabs = dt
        split = QSplitter(Qt.Vertical); split.setChildrenCollapsible(False); split.setHandleWidth(9)
        split.setToolTip("")
        top = QWidget(); tv = QVBoxLayout(top); tv.setContentsMargins(0, 0, 0, 0)
        crow = QHBoxLayout()
        self.cache_label = QLabel("Cache size: …"); self.cache_label.setObjectName("muted")
        self.cache_label.setToolTip("Decoded audio, alignments, synced dub tracks and transcripts kept so "
                                    "an episode is written again quickly")
        clear_b = QPushButton("Clear Cache"); clear_b.clicked.connect(self.clear_cache)
        crow.addWidget(self.cache_label); crow.addSpacing(12); crow.addWidget(clear_b); crow.addStretch(1)
        tv.addWidget(card(self.out_bar, g, crow)); tv.addWidget(self.queue, 1); tv.addLayout(act)
        QTimer.singleShot(0, self.update_cache_size)
        split.addWidget(top); split.addWidget(dt); split.setSizes([520, 300])
        v.addWidget(split, 1)
        return w

    # ---------------- state helpers
    def _save(self):
        try:
            self.p.save(STATE)
        except OSError:
            pass

    def cur_dub(self):
        i = max(0, min(self.dub_pick.currentIndex(), len(self.p.dubs) - 1))
        return self.p.dubs[i] if self.p.dubs else None

    def _load_dub(self, i):
        if not self.p.dubs:
            return
        self.dub_pick.set_tracks(len(self.p.dubs), i)
        self.dub_trash.setVisible(len(self.p.dubs) >= 2)
        d = self.cur_dub()
        self.lang_box.set_code(d.lang)
        self.audio_mode.blockSignals(True); self.audio_mode.setCurrentIndex(1 if d.audio_mode == "track" else 0)
        self.audio_mode.blockSignals(False)
        self.lang_group.setVisible(d.audio_mode != "track"); self.stream.setVisible(d.audio_mode == "track")
        self.dub_bar.set(d.folder); self.track_name.setText(d.name); self.lang.setText(d.lang)
        self.stream.blockSignals(True); self.stream.setValue(d.stream + 1); self.stream.blockSignals(False)
        self.default.blockSignals(True); self.default.setChecked(d.default); self.default.blockSignals(False)
        self.sub_dub.set_tracks(len(self.p.dubs), self.dub_pick.currentIndex())
        self._load_sub(self.sub_dub.currentIndex())
        self.fill_match()

    def _dub_set(self, k, v, rescan=False):
        d = self.cur_dub()
        if d is None:
            return
        if k == "folder" and v == d.folder and v == "":
            return                               # nothing to change (no folder before either)
        setattr(d, k, v)
        if k == "folder":
            d.overrides = {}                     # a new folder brings back removed files
        if k == "folder" and v and not d.lang:
            self.bg(("files", id(d)), "Reading files", d.files, self._language_from_files)
        if k == "name":
            self._load_dub(self.dub_pick.currentIndex())
        self._save()
        if rescan:
            self.refresh_all()

    def _set_language(self, code):
        """Language picked (dropdown, code box or a dropped file): code, and a track name if empty."""
        d = self.cur_dub()
        code = lang_code(code)
        if d is None or not code:
            return
        d.lang = code
        if not d.sub_lang:
            d.sub_lang = code              # embedded subtitles: same language unless chosen
        if not d.sub_name.strip():
            d.sub_name = f"{lang_name(code)} (CC)"
        self._save()
        self._load_dub(self.dub_pick.currentIndex())

    def _audio_mode(self, i):
        self._dub_set("audio_mode", "track" if i == 1 else "language")
        self.lang_group.setVisible(i == 0); self.stream.setVisible(i == 1)
        self.fill_match()

    def _probe(self, paths):
        todo = [p for p in paths if p not in self.track_cache and p not in self.probing]
        if not todo:
            return
        self.probing.update(todo)
        wk = ProbeWorker(todo)
        wk.probed.connect(self._probed)
        wk.finished.connect(lambda wk=wk: self.probe_workers.remove(wk) if wk in self.probe_workers else None)
        self.probe_workers.append(wk)
        wk.start()

    def _probed(self, path, tracks):
        self.track_cache[path] = tracks
        self.probing.discard(path)
        if not self._match_timer.isActive():
            self._match_timer.start(250)      # redraw once per batch, not per file

    @staticmethod
    def _track_text(k, t):
        code = t.get("lang") or t.get("raw")
        bits = [f"#{k + 1}", f"{lang_name(code)} ({code})" if lang_name(code) else code or "no language tag"]
        if t.get("title"):
            bits.append(f"“{t['title']}”")
        return " · ".join(bits)

    def _code_typed(self):
        t = self.lang.text().strip()
        if not t:
            d = self.cur_dub()
            if d:
                d.lang = ""; self._save(); self.lang_box.set_code("")
            return
        if lang_code(t):
            self._set_language(t)
        else:
            QMessageBox.warning(self, "DubSync", f"\"{t}\" is not an ISO 639 language code.")
            self.lang.setText(self.cur_dub().lang if self.cur_dub() else "")

    def _language_from_files(self, files):
        """The first media file's first audio language, read in the background."""
        d = self.cur_dub()
        f = next((f for f in files if f.lower().endswith((".mkv", ".mp4", ".avi", ".m4v", ".ts", ".webm", ".mka",
                  ".m4a", ".aac", ".opus", ".flac", ".wav", ".ac3", ".mp3")) and os.path.isfile(f)), None)
        if d is None or f is None:
            return

        def apply(code):
            if code and d in self.p.dubs:
                k = self.p.dubs.index(d)
                if k != self.dub_pick.currentIndex():
                    d.lang = lang_code(code); self._save(); return
                self._set_language(code)
        self.bg(("lang", id(d)), "Reading the audio language", lambda: first_audio_language(f), apply)

    def _ref_dropped(self, paths):
        """Dropped reference files (or a folder's) go after the current list, in name order."""
        if self._busy():
            return
        self.bg("drop-ref", "Adding files", lambda: media_in(paths), self._ref_files_in)

    def _ref_files_in(self, files):
        have = {r["ref"] for r in self.rows}
        new = [f for f in files if f not in have]
        self.p.ref_skip = [f for f in self.p.ref_skip if f not in new]
        self.p.ref_added += [f for f in new if f not in self.p.ref_added]
        self.refresh_all()

    def _dub_dropped(self, paths):
        """Dropped dub files (or a folder's), in name order, fill the episodes after the last
        one that has a dub file; the language comes from the first file if none is chosen."""
        d = self.cur_dub()
        if d is None or self._busy():
            return
        self.bg("drop-dub", "Adding files", lambda: media_in(paths), lambda files: self._dub_files_in(d, files))

    def _dub_files_in(self, d, files):
        if d is not self.cur_dub():
            return
        col = [r["dubs"].get(d.label) or [] for r in self.rows]
        have = {f for fs in col for f in fs}
        new = [f for f in files if f not in have]
        if not new:
            return
        self._language_from_files(new)
        start = max((i + 1 for i, fs in enumerate(col) if fs), default=0)
        for r, f in zip(self.rows[start:], new):
            d.overrides[r["ref"]] = [f]
            r["dubs"][d.label] = [f]
        left = len(new) - len(self.rows[start:])
        self._rows_edited()
        if left > 0:
            QMessageBox.information(self, "DubSync", f"{left} dropped file(s) were left out: there are no more "
                                    "reference episodes after the current dub files.")

    @staticmethod
    def _folder_dropped(paths, bar):
        """A file or folder dropped on a tab sets that tab's folder (a file's own folder)."""
        folder = paths[0] if os.path.isdir(paths[0]) else os.path.dirname(paths[0])
        bar.set(folder); bar.changed.emit(folder)

    def _subs_dropped(self, paths):
        """Subtitle files or folders dropped on the subtitle tab go into the file list."""
        self.bg("drop-sub", "Adding files", lambda: media_in(paths, SUB_EXT), self._sub_files_in)

    def _sub_files_in(self, files):
        if not files:
            return
        k = [m[0] for m in SUB_MODES].index("folder")
        if self.sub_mode.currentIndex() != k:
            self.sub_mode.setCurrentIndex(k)
        for f in files:
            self.sub_right.add_path(f)
        self._sub_files_changed()

    def add_dub(self):
        used = {d.label for d in self.p.dubs}
        k = 1
        while f"Dub #{k}" in used:
            k += 1
        self.p.dubs.append(DubSource(label=f"Dub #{k}", preset="", name="", lang="", sub_name=""))
        self._load_dub(len(self.p.dubs) - 1); self._save(); self.refresh_all()

    def remove_dub(self, i):
        if len(self.p.dubs) < 2 or not (0 <= i < len(self.p.dubs)):
            return
        if QMessageBox.question(self, "DubSync", f"Remove Track {i + 1}?") != QMessageBox.Yes:
            return
        del self.p.dubs[i]
        self._load_dub(0); self._save(); self.refresh_all()

    def _load_sub(self, i):
        if i < 0 or i >= len(self.p.dubs):
            return
        d = self.p.dubs[i]
        self.sub_mode.blockSignals(True)
        self.sub_mode.setCurrentIndex([m for m, _ in SUB_MODES].index(d.sub_mode))
        self.sub_mode.blockSignals(False)
        self.sub_name.setText(d.sub_name)
        self.sub_stream.blockSignals(True); self.sub_stream.setValue(d.sub_stream + 1); self.sub_stream.blockSignals(False)
        self.sub_sel.blockSignals(True); self.sub_sel.setCurrentIndex(1 if d.sub_select == "track" else 0)
        self.sub_sel.blockSignals(False)
        self.sub_code.setText(d.sub_lang); self.sub_lang_box.set_code(d.sub_lang)
        self.whisper.blockSignals(True); self.whisper.setChecked(d.whisper); self.whisper.blockSignals(False)
        self.sub_separate.blockSignals(True); self.sub_separate.setChecked(d.sub_separate); self.sub_separate.blockSignals(False)
        self._sub_vis()

    def _sub_set(self, k, v):
        i = self.sub_dub.currentIndex()
        if 0 <= i < len(self.p.dubs):
            setattr(self.p.dubs[i], k, v); self._save()

    def _sub_mode(self, i):
        self._sub_set("sub_mode", SUB_MODES[i][0]); self._sub_vis()

    def _sub_vis(self):
        mode = SUB_MODES[self.sub_mode.currentIndex()][0]
        self.sub_panel.setVisible(mode == "folder")
        if hasattr(self, "sub_clear"):
            self.sub_clear.setVisible(mode == "folder")
        emb = mode == "embedded"
        self.sub_emb.setVisible(emb); self.sub_emb_label.setVisible(emb); self.sub_embed.setVisible(emb)
        if emb:
            sel_track = self.sub_sel.currentIndex() == 1
            self.sub_stream.setVisible(sel_track)
            self._fill_sub_embed()
        if mode == "folder":
            self._fill_sub_lists()

    # -------- embedded subtitles: the track each dub file uses
    def _sub_select(self, i):
        self._sub_set("sub_select", "track" if i == 1 else "language"); self._sub_vis()

    def _sub_language(self, code):
        i = self.sub_dub.currentIndex()
        code = lang_code(code) if code else ""
        if not (0 <= i < len(self.p.dubs)):
            return
        self.p.dubs[i].sub_lang = code; self._save()
        self.sub_code.setText(code); self.sub_lang_box.set_code(code)
        self._fill_sub_embed()

    def _sub_code_typed(self):
        t = self.sub_code.text().strip()
        if t and not lang_code(t):
            QMessageBox.warning(self, "DubSync", f"\"{t}\" is not an ISO 639 language code.")
            i = self.sub_dub.currentIndex()
            self.sub_code.setText(self.p.dubs[i].sub_lang if 0 <= i < len(self.p.dubs) else "")
            return
        self._sub_language(t)

    def _probe_subs(self, paths):
        todo = [p for p in paths if p not in self.sub_cache and p not in self.sub_probing]
        if not todo:
            return
        self.sub_probing.update(todo)
        wk = ProbeWorker(todo, subtitle_tracks)

        def got(path, tracks):
            self.sub_cache[path] = tracks; self.sub_probing.discard(path)
            if not self._sub_timer.isActive():
                self._sub_timer.start(250)
        wk.probed.connect(got)
        wk.finished.connect(lambda wk=wk: self.probe_workers.remove(wk) if wk in self.probe_workers else None)
        self.probe_workers.append(wk)
        wk.start()

    def _fill_sub_embed(self):
        i = self.sub_dub.currentIndex()
        if not (0 <= i < len(self.p.dubs)) or self.p.dubs[i].sub_mode != "embedded":
            return
        d = self.p.dubs[i]
        rows = [(r, f) for r in self.rows for f in (r["dubs"].get(d.label) or [])]
        t = self.sub_embed
        t.setUpdatesEnabled(False)
        t.setRowCount(len(rows))
        self._probe_subs([f for _, f in rows])
        for k, (r, f) in enumerate(rows):
            t.setItem(k, 0, cell(Project.episode_of(r["ref"])))
            t.setItem(k, 1, cell(os.path.basename(f), tip=f))
            tracks = self.sub_cache.get(f)
            if tracks is None:
                t.setItem(k, 2, cell("checking…", MUTED)); continue
            j, tr = Project.pick_sub(d, tracks)
            if j is None:
                why = ("no subtitle tracks" if not tracks else
                       f"no subtitle track {d.sub_stream + 1}" if d.sub_select == "track" else
                       "choose a language" if not d.sub_lang else f"no {lang_name(d.sub_lang) or d.sub_lang} subtitles")
                t.setItem(k, 2, cell(why, BAD)); t.item(k, 1).setForeground(BAD)
            else:
                t.setItem(k, 2, cell(self._track_text(j, tr)))
        t.setUpdatesEnabled(True)

    # -------- subtitle files, lined up against the dub files
    def _fill_sub_lists(self):
        i = self.sub_dub.currentIndex()
        if not (0 <= i < len(self.p.dubs)):
            return
        d = self.p.dubs[i]
        order = Project.dub_order(d, self.rows)
        only = not order                    # subtitles only: the rows are the reference episodes
        if only:
            order = [r["ref"] for r in self.rows]
        self.sub_left_label.setText("Episodes" if only else "Dub files")
        self.sub_left.clear()
        for f in order:
            it = QListWidgetItem(Project.episode_of(f) if only else os.path.basename(f))
            it.setToolTip(f); self.sub_left.addItem(it)
        self.sub_right.blockSignals(True); self.sub_right.set_paths(d.sub_files); self.sub_right.blockSignals(False)

    def _sub_files_changed(self):
        self._sub_set("sub_files", self.sub_right.paths())

    def _sub_add_files(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "Subtitle files", "", "Subtitles (*.srt *.ass *.ssa *.vtt *.sup)")
        for f in fs:
            self.sub_right.add_path(f)
        if fs:
            self._sub_files_changed()

    def _sub_add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Subtitle folder")
        if d:
            self.bg("drop-sub", "Adding files", lambda: media_in([d], SUB_EXT), self._sub_files_in)

    def _sub_move(self, step):
        paths, rows = move_block(self.sub_right.paths(), [self.sub_right.row(it) for it in self.sub_right.selectedItems()], step)
        self.sub_right.set_paths(paths); select_rows(self.sub_right, rows)
        self._sub_files_changed()

    def _ref_move(self, step):
        """Reference files in a hand-made order (the order they are listed and run in)."""
        if self._busy():
            return
        sel = self._sel_rows(self.ref_table)
        order, rows = move_block(list(range(len(self.rows))), sel, step)
        if rows == sel:
            return
        self.rows = [self.rows[k] for k in order]
        self.p.ref_order = [r["ref"] for r in self.rows]
        self._save(); self.fill_ref(); self.fill_match(); self._after_rows_changed()
        select_rows(self.ref_table, rows)

    def _dub_move(self, step):
        """Move the selected dub files up or down against the reference files (fixes a pairing)."""
        d = self.cur_dub()
        if d is None or self._busy():
            return
        col = [r["dubs"].get(d.label) or [] for r in self.rows]
        new, rows = move_block(col, self._sel_rows(self.match), step)
        for r, old, files in zip(self.rows, col, new):
            if files != old:
                d.overrides[r["ref"]] = files
                r["dubs"][d.label] = files
        self._save(); self.fill_match(); self._after_rows_changed()
        select_rows(self.match, rows)

    def _ref_sort(self):
        if self._busy():
            return
        self.rows.sort(key=lambda r: natural_key(r["ref"]))
        self.p.ref_order = [r["ref"] for r in self.rows]
        self._save(); self.fill_ref(); self.fill_match(); self._after_rows_changed()

    def _dub_sort(self):
        """The dub files sorted by name, in the episodes that have one (empty ones stay empty)."""
        d = self.cur_dub()
        if d is None or self._busy():
            return
        slots = [i for i, r in enumerate(self.rows) if r["dubs"].get(d.label)]
        files = sorted((self.rows[i]["dubs"][d.label] for i in slots), key=lambda fs: natural_key(fs[0]))
        for i, fs in zip(slots, files):
            r = self.rows[i]
            if r["dubs"][d.label] != fs:
                d.overrides[r["ref"]] = fs
                r["dubs"][d.label] = fs
        self._save(); self.fill_match(); self._after_rows_changed()

    def _sub_sort(self):
        self.sub_right.set_paths(sorted(self.sub_right.paths(), key=natural_key))
        self._sub_files_changed()

    def _sub_remove(self):
        for it in self.sub_right.selectedItems():
            self.sub_right.takeItem(self.sub_right.row(it))
        self._sub_files_changed()

    def _ref_trash(self):
        rows = self._sel_rows(self.ref_table)
        if rows:
            return self._remove_refs(rows)
        if self._busy():
            return
        self.ref_bar.set(""); self.p.ref_folder = ""; self.p.ref_skip = []; self.p.ref_order = []; self.p.ref_added = []
        self.refresh_all()

    def _dub_trash(self):
        if self.match.selectedItems():
            return self._remove_dub_files()
        if self._busy():
            return
        self.dub_bar.set(""); self._dub_set("folder", "", rescan=True)

    def _sub_trash(self):
        if self.sub_right.selectedItems():
            self._sub_remove()
        else:
            self._sub_clear()
        self.sub_clear.set_selected(False)

    def _sub_clear(self):
        self.sub_right.clear(); self._sub_files_changed()

    def _opts(self):
        self.p.whisper_model = self.wmodel.currentText()
        self._save(); self.fill_queue()

    # ---------------- pairing / tables
    # -------- background work: the window never waits on the disk or ffprobe
    def bg(self, key, label, fn, cb):
        """Run fn() in a thread and cb(result) on the UI thread; the header shows label meanwhile."""
        th = Bg(fn)
        self.busy[key] = label; self._show_busy()

        def done(res):
            self.busy.pop(key, None); self._show_busy()
            if isinstance(res, Exception):
                self.busy_label.setText(f"Error: {res}")
                return
            cb(res)
        th.done.connect(done)
        th.finished.connect(lambda: self.bg_threads.remove(th) if th in self.bg_threads else None)
        self.bg_threads.append(th)
        th.start()

    def _show_busy(self):
        self.busy_label.setText(" · ".join(dict.fromkeys(self.busy.values())) + ("…" if self.busy else ""))

    def refresh_all(self):
        """Rescan the folders and reports in the background; the tables fill when it is done
        (a newer refresh wins over an older one still running)."""
        import copy
        self._save()
        self.gen += 1
        gen, p = self.gen, copy.deepcopy(self.p)

        def work():
            rows = p.rows()
            sizes, reports = {}, {}
            for r in rows:
                try:
                    sizes[r["ref"]] = os.path.getsize(r["ref"])
                except OSError:
                    sizes[r["ref"]] = 0
                reports[r["out"]] = self._report_for(r)
            return rows, sizes, reports

        self.bg(("rows", gen), "Reading files", work, lambda res: self._rows_ready(gen, res))

    def _rows_ready(self, gen, res):
        if gen != self.gen:
            return
        self.rows, sizes, reports = res
        self.sizes.update(sizes); self.report_cache.update(reports)
        self.fill_ref(); self.fill_match(); self.fill_queue(); self._rows_edited_subs()
        if self.tabs.currentWidget() is getattr(self, "tracks_page", None):
            self.load_tracks()
        if hasattr(self, "sub_panel") and SUB_MODES[self.sub_mode.currentIndex()][0] == "folder":
            self._fill_sub_lists()

    def _rows_edited_subs(self):
        if hasattr(self, "sub_embed"):
            self._fill_sub_embed()

    def _rows_edited(self):
        """self.rows was changed in place (no disk): redraw what shows it."""
        self._save(); self.fill_ref(); self.fill_match(); self._after_rows_changed()

    def fill_ref(self):
        refs = [r["ref"] for r in self.rows]
        self.ref_table.setUpdatesEnabled(False)
        self.ref_table.setRowCount(len(refs))
        for i, r in enumerate(refs):
            if r not in self.sizes:
                try:
                    self.sizes[r] = os.path.getsize(r)
                except OSError:
                    self.sizes[r] = 0
            self.ref_table.setItem(i, 0, cell(Project.episode_of(r)))
            self.ref_table.setItem(i, 1, cell(os.path.basename(r), tip=r))
            self.ref_table.setItem(i, 2, cell(f"{self.sizes[r] / 2 ** 20:,.0f} MB"))
        self.ref_table.setUpdatesEnabled(True)

    def _after_rows_changed(self):
        """Queue and subtitle lists follow the new order; the queue (it reads every
        report) is redrawn when its tab is shown."""
        self.queue_dirty = True
        if self.tabs.currentWidget() is self.run_page:
            self._show_queue()
        if hasattr(self, "sub_panel") and SUB_MODES[self.sub_mode.currentIndex()][0] == "folder":
            self._fill_sub_lists()
        self._rows_edited_subs()

    def _show_queue(self):
        if self.queue_dirty:
            self.queue_dirty = False
            self.fill_queue()

    def fill_match(self):
        d = self.cur_dub()
        if d is None:
            return
        self.match.setUpdatesEnabled(False)
        try:
            self._fill_match(d)
        finally:
            self.match.setUpdatesEnabled(True)

    def _fill_match(self, d):
        self.match.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            files = r["dubs"].get(d.label, [])
            self.match.setItem(i, 0, cell(Project.episode_of(r["ref"])))
            self.match.setItem(i, 1, cell(os.path.basename(r["ref"]), tip=r["ref"]))
            txt = " + ".join(os.path.basename(f) for f in files) if files else "---"
            self.match.setItem(i, 2, cell(txt, None if files else MUTED, "\n".join(files)))
            if r["ref"] in d.overrides:
                self.match.item(i, 2).setForeground(ACCENT)
            if not files:
                self.match.setItem(i, 3, cell(""))
                continue
            self._probe(files)
            used, missing, pending = [], False, False
            for f in files:
                tracks = self.track_cache.get(f)
                if tracks is None:
                    pending = True
                    continue
                k, t = Project.pick_track(d, tracks)
                if k is None:
                    missing = True
                else:
                    used.append(self._track_text(k, t))
            if pending:
                self.match.setItem(i, 3, cell("checking…", MUTED))
            elif missing:
                why = ("choose a language" if d.audio_mode != "track" and not d.lang else
                       f"no {lang_name(d.lang) or d.lang} audio track" if d.audio_mode != "track" else
                       f"no audio track {d.stream + 1}")
                self.match.setItem(i, 3, cell(why, BAD))
                self.match.item(i, 2).setForeground(BAD)
            else:
                self.match.setItem(i, 3, cell(" + ".join(used)))

    # -------- cache: the work folder of the GUI's runs
    def _cache_root(self):
        return os.path.join(APP_DIR, "work", "projects")

    def update_cache_size(self):
        root = self._cache_root()

        def size():
            n = 0
            for d, _, fs in os.walk(root):
                for f in fs:
                    try:
                        n += os.path.getsize(os.path.join(d, f))
                    except OSError:
                        pass
            return n
        self.bg("cache", "Measuring the cache", size,
                lambda n: self.cache_label.setText(f"Cache size: {n / 1024 ** 3:.2f} GB" if n >= 1024 ** 3 / 10
                                                   else f"Cache size: {n / 1024 ** 2:.0f} MB"))

    def clear_cache(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "DubSync", "The cache cannot be cleared while running."); return
        if QMessageBox.question(self, "DubSync", "Clear the cache? Episodes written again are then synced "
                                "from the start (the output files are not touched).") != QMessageBox.Yes:
            return
        root = self._cache_root()

        def clear():
            for d, _, fs in os.walk(root):
                for f in fs:
                    if f != "report.json":          # finished episodes stay shown as done
                        try:
                            os.remove(os.path.join(d, f))
                        except OSError:
                            pass
        self.bg("cache-clear", "Clearing the cache", clear, lambda _: self.update_cache_size())

    def _first_ref_dir(self):
        """Folder of the first reference file (the files may come from several folders)."""
        return os.path.dirname(self.rows[0]["ref"]) if self.rows else ""

    def _ref_open_dir(self):
        """The reference folder; with files from several folders, the first file's folder."""
        dirs = {os.path.dirname(r["ref"]) for r in self.rows}
        return self._first_ref_dir() if len(dirs) > 1 or not self.p.ref_folder else ""

    def _first_dub_dir(self):
        d = self.cur_dub()
        f = next((f for r in self.rows for f in (r["dubs"].get(d.label) or [])), None) if d else None
        return os.path.dirname(f) if f else ""

    def _busy(self):
        if self.worker and self.worker.isRunning():
            self.status.setText("Files cannot be removed while running.")
            return True
        return False

    def _remove_refs(self, rows):
        """Reference episodes removed from the project (re-choosing the folder brings them back)."""
        if not rows or self._busy():
            return
        gone = {self.rows[i]["ref"] for i in rows if i < len(self.rows)}
        self.p.ref_skip += sorted(gone)
        self.rows = [r for r in self.rows if r["ref"] not in gone]
        self._rows_edited()
        self._select_after_delete(self.ref_table, rows)

    def _remove_dub_files(self):
        """The selected episodes' dub files are left out (re-choosing the folder brings them back)."""
        d = self.cur_dub()
        rows = self._sel_rows(self.match)
        if d is None or not rows or self._busy():
            return
        for i in rows:
            d.overrides[self.rows[i]["ref"]] = []
            self.rows[i]["dubs"][d.label] = []
        self._rows_edited()
        self._select_after_delete(self.match, rows)

    @staticmethod
    def _select_after_delete(table_, rows):
        """After removing rows: the one just above them, or the first one."""
        if table_.rowCount():
            r = max(0, min(rows) - 1)
            select_rows(table_, [min(r, table_.rowCount() - 1)])
            table_.setFocus()

    def _sel_rows(self, t):
        return sorted({i.row() for i in t.selectedItems()})

    def fill_queue(self):
        self.fill_timeline()
        self.reports = {}
        self.queue.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            chk = QTableWidgetItem(); chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable); chk.setCheckState(Qt.Unchecked)
            self.queue.setItem(i, 0, chk)
            self.queue.setItem(i, 1, cell(r["out"]))
            have = sum(1 for v in r["dubs"].values() if v)
            rep = self.report_cache.get(r["out"])
            if rep:
                self.reports[i] = rep
                self._show_status(i, rep)
            else:
                self.queue.setItem(i, 2, cell("ready" if have else "no dub", MUTED))

    @staticmethod
    def _report_for(r):
        import re as _re
        wd = os.path.join(APP_DIR, "work", "projects", _re.sub(r'[\\/:*?"<>|]', "_", r["out"]))
        rp = os.path.join(wd, "report.json")
        if os.path.exists(rp):
            try:
                return json.load(open(rp, encoding="utf-8"))
            except ValueError:
                return None
        return None

    def _show_status(self, i, rep):
        from .subqa import short
        qa_bad = [k for k, d in rep.get("dubs", {}).items() if (d.get("qa") or {}).get("verdict") == "check"]
        ok = rep.get("ok") and not qa_bad
        done = bar_cell(100, "100% · Done" if ok else "100% · Done, check")
        parts, tips = [], []
        for k, d in rep.get("dubs", {}).items():
            v = d.get("verify", {})
            q = d.get("qa") or {}
            if d.get("subtitle"):
                parts.append(f"{k}: subtitles")
                tips.append(f"{k}: {os.path.basename(d['subtitle'])}")
                continue
            s = f"{k} max {v.get('max_ms', 0):.0f} ms"
            if q.get("line_match") is not None:
                s += f", {q['line_match']:.0%} of lines successfully matched"
            if q.get("hole_s"):
                s += f", {q['hole_s']:.0f} s no dub"
            parts.append(s)
            tips.append(f"{k}: {short(q)}")
        done.setToolTip("\n".join(parts + [""] + tips))
        self.queue.setItem(i, 2, done)
        self.queue.setItem(i, 3, cell(mmss(rep.get("seconds", 0))))

    def fill_warnings(self):
        """Episodes whose result needs a look, with the reasons."""
        import re as _re
        names = {_re.sub(r"\W+", "", d.label.lower()) or "dub": f"Track {k + 1}" for k, d in enumerate(self.p.dubs)}
        out = []
        for r in self.rows:
            rep = self.report_cache.get(r["out"])
            if not rep:
                continue
            for key, d in (rep.get("dubs") or {}).items():
                q = d.get("qa") or {}
                why = [_re.sub(r"only (\d+%) of lines heard in the audio", r"\1 of lines successfully matched", x)
                       for x in q.get("reasons") or []]      # older reports
                if not d.get("ok", True):
                    v = d.get("verify") or {}
                    if v.get("over_50ms"):
                        why.append(f"{v['over_50ms']} stretch(es) off by more than 50 ms (max {v.get('max_ms', 0):.0f} ms)")
                    bad = sum(1 for c in d.get("cuts") or [] if c.get("fail"))
                    if bad:
                        why.append(f"{bad} cut(s) between dub segments are off")
                if why or q.get("verdict") == "check":
                    out.append((r["out"], names.get(key, key), "; ".join(why) or "check"))
            if rep.get("dropped"):
                out.append((r["out"], "", f"dropped {rep['dropped'].get('dub')}: another episode"))
        t = self.warnings
        t.setRowCount(len(out))
        for i, (ep, tr, why) in enumerate(out):
            t.setItem(i, 0, cell(ep)); t.setItem(i, 1, cell(tr)); t.setItem(i, 2, cell(why, tip=why))
        t.resizeRowsToContents()
        self.bottom_tabs.setTabText(1, f"Warnings ({len(out)})" if out else "Warnings")

    def fill_timeline(self):
        import re as _re
        self.fill_warnings()
        n = len(self.p.dubs)
        if self.tl_pick.count() != n:
            cur = max(0, self.tl_pick.currentIndex())
            self.tl_pick.blockSignals(True); self.tl_pick.clear()
            self.tl_pick.addItems([f"Track {k + 1}" for k in range(n)])
            self.tl_pick.setCurrentIndex(min(cur, n - 1)); self.tl_pick.blockSignals(False)
        k = self.tl_pick.currentIndex()
        if not (0 <= k < n):
            return
        key = _re.sub(r"\W+", "", self.p.dubs[k].label.lower()) or "dub"
        t = self.timeline
        t.setUpdatesEnabled(False)
        t.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            t.setItem(i, 0, cell(r["out"]))
            rep = self.report_cache.get(r["out"]) or {}
            m = ((rep.get("dubs") or {}).get(key) or {}).get("mapping") or {}
            dur = m.get("ref_duration") or 0
            spans = []
            info = []
            if dur > 0:
                for sg in m.get("segments", []):
                    a, b = max(0.0, sg["ref_start"]) / dur, min(dur, sg["ref_end"]) / dur
                    if b > a:
                        spans.append((a, b))
                        info.append((a, b, max(0.0, sg["ref_start"]), min(dur, sg["ref_end"]), sg["offset"] * 1000))
            it = QTableWidgetItem(""); it.setData(SPANS, spans); it.setData(SEGINFO, info); it.setData(Qt.UserRole + 5, dur)
            covered = sum(b - a for a, b in spans)
            it.setData(Qt.UserRole + 4, f"{covered:.0%} of the episode has dub audio" if dur else "not synced yet")
            t.setItem(i, 1, it)
        t.setUpdatesEnabled(True)

    # ---------------- run
    def _picked_rows(self):
        """Selected or ticked episodes in the queue."""
        ticked = {i for i in range(self.queue.rowCount())
                  if self.queue.item(i, 0) is not None and self.queue.item(i, 0).checkState() == Qt.Checked}
        return sorted(ticked | set(self._sel_rows(self.queue)))

    def _run_label(self):
        if self.worker and self.worker.isRunning():
            return
        self.run_b.setText("Run Selected" if self._picked_rows() else "Run All")

    def run_clicked(self):
        if self.worker and self.worker.isRunning():
            self.stop()
        else:
            self.start()

    def start(self):
        work_root = os.path.join(APP_DIR, "work", "projects")
        hardsub_dir = os.path.join(APP_DIR, "work", "hardsub_srt")
        missing = sorted({f for r in self.rows for fs in r["dubs"].values() for f in fs if f not in self.track_cache})
        emb = {d.label for d in self.p.dubs if d.sub_mode == "embedded"}
        missing_s = sorted({f for r in self.rows for lab, fs in r["dubs"].items() if lab in emb for f in fs
                            if f not in self.sub_cache})
        if missing or missing_s:                  # tracks of files not probed yet, then start
            self.run_b.setEnabled(False)

            def got(res):
                a, s_ = res
                self.track_cache.update(a); self.sub_cache.update(s_); self.run_b.setEnabled(True)
                self.start()
            self.bg("tracks", "Checking tracks", lambda: ({f: audio_tracks(f) for f in missing},
                                                         {f: subtitle_tracks(f) for f in missing_s}), got)
            return
        jobs = self.p.jobs(self.rows, work_root, hardsub_dir, tracks_of=lambda f: self.track_cache.get(f, []),
                           subs_of=lambda f: self.sub_cache.get(f, []))
        by_out = {j.name: j for j in jobs}
        ticked = self._picked_rows()
        todo = ticked or [i for i in range(len(self.rows)) if i not in self.reports]
        sel = [(i, by_out[self.rows[i]["out"]]) for i in todo if self.rows[i]["out"] in by_out]
        if not sel:
            QMessageBox.information(self, "DubSync", "Nothing to do: every episode with a dub is done. "
                                    "Tick episodes to run them again.")
            return
        if not self.p.out_folder:
            box = QMessageBox(QMessageBox.Warning, "DubSync",
                              f"No output folder is set: the {len(sel)} reference file(s) will be overwritten "
                              "with the synced files (same folder and name, as .mkv).\n\n"
                              "The original files cannot be recovered. Continue?",
                              QMessageBox.Yes | QMessageBox.Cancel, self)
            box.setDefaultButton(QMessageBox.Cancel)
            if box.exec() != QMessageBox.Yes:
                return
        self.run_dubs = {i: [d.label for d in job.dubs] for i, job in sel}
        for i, _ in sel:
            self.queue.setItem(i, 2, bar_cell(0, "Queued"))
        self.worker = Worker(sel, hardsub_dir, "DubSync extractor", 0 if self.par.isChecked() else 1)
        self.worker.progress.connect(self.on_progress)
        self.worker.done.connect(self.on_done)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.on_finished)
        self.run_b.setText("Stop")
        self.worker.start()

    def stop(self):
        if self.worker:
            self.worker.stop = True
            self.run_b.setEnabled(False)
            self.status.setText("Stopping…")

    def on_progress(self, i, msg):
        if i < 0:
            self.status.setText(msg)
            self.log.appendPlainText(msg)
            return
        pct, step = self._step(i, msg)
        old = self.queue.item(i, 2)
        if old is not None and old.data(PCT) is not None and pct < old.data(PCT):
            pct = old.data(PCT)          # a sub-step message: keep the bar where it is
        self.queue.setItem(i, 2, bar_cell(pct, f"{pct}% · {step}"))
        import re as _re
        if not _re.search(r"[1-9]\d*%$", msg):      # the log gets each step once, not every percent
            self.log.appendPlainText(f"[{self.rows[i]['out']}] {_re.sub(r' 0%$', '', msg)}")

    # share of an episode each step starts at: reference decode, then per dub
    # decode -> align -> repair -> render -> whisper, then the mux
    DUB_STEPS = {"decoding": (0, "decoding"), "aligning": (10, "aligning"), "repair": (50, "repairing gaps"),
                 "rendering": (60, "rendering audio"), "whisper": (75, "checking subtitles (Whisper)")}
    STEP_END = {"decoding": 10, "aligning": 50, "repair": 60, "rendering": 75, "whisper": 100}

    def _step(self, i, msg):
        """Overall percent and step name: each step owns a share of the bar and its own
        "NN%" (sent while it runs) moves the bar through that share."""
        import re as _re
        lab, _, what = msg.partition(": ")
        m = _re.search(r"(\d+)%$", what)
        f = int(m.group(1)) / 100 if m else 0.0
        labels = self.run_dubs.get(i, [])
        own = f" {round(f * 100)}%"           # the step's own percentage beside the overall one
        if lab == "ref":
            return round(3 * f), "decoding reference" + own
        if lab == "mux":
            return 95 + round(5 * f), "writing mkv" + own
        if lab in labels:
            key = next((k for k in self.DUB_STEPS if what.startswith(k)), None)
            if key:
                base, name = self.DUB_STEPS[key]
                local = base + (self.STEP_END[key] - base) * f
                n = len(labels); k = labels.index(lab)
                pct = 3 + round(92 * (k + local / 100) / n)
                return pct, (f"Track {k + 1}: " if n > 1 else "") + name + own
        if msg.startswith("extracting subtitles"):
            return 0, "extracting burned-in subtitles"
        return 0, msg[:60]

    def on_done(self, i, rep):
        from .multi import summary
        self.reports[i] = rep
        self.report_cache[self.rows[i]["out"]] = rep
        self._show_status(i, rep)
        self.fill_timeline()
        self.log.appendPlainText(f"[{self.rows[i]['out']}] ✓ {summary(rep)}")

    def on_failed(self, i, err):
        if err == "stopped":
            old = self.queue.item(i, 2)
            pct = old.data(PCT) if old is not None and old.data(PCT) is not None else 0
            self.queue.setItem(i, 2, bar_cell(pct, f"{pct}% · Stopped", MUTED))
            self.log.appendPlainText(f"[{self.rows[i]['out']}] stopped")
            return
        self.queue.setItem(i, 2, bar_cell(100, "Failed", BAD))
        self.log.appendPlainText(f"[{self.rows[i]['out']}] ✗ {err}")

    def on_finished(self):
        self.update_cache_size()
        for i in range(self.queue.rowCount()):             # queued but never started
            it = self.queue.item(i, 2)
            if it is not None and it.text() == "Queued":
                self.queue.setItem(i, 2, cell("ready", MUTED))
        self.run_b.setEnabled(True); self._run_label()
        self.status.setText("")


def theme(app):
    app.setStyle("Fusion")
    pal = QPalette()
    for role, c in ((QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, SURFACE),
                    (QPalette.AlternateBase, SURFACE2), (QPalette.Text, TEXT), (QPalette.Button, SURFACE),
                    (QPalette.ButtonText, TEXT), (QPalette.Highlight, SELECT), (QPalette.HighlightedText, ON_ACCENT),
                    (QPalette.ToolTipBase, SURFACE), (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, MUTED)):
        pal.setColor(role, c)
    app.setPalette(pal)
    app.setStyleSheet(QSS)


def main():
    if os.name == "nt":
        # its own taskbar entry and icon instead of python's
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Furretar.DubSync")
        except (AttributeError, OSError):
            pass
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(os.path.join(ICONS, "dubsync.svg")))
    theme(app)
    w = Main(); w.show()
    if os.environ.get("DUBSYNC_SCREENSHOT"):
        from PySide6.QtCore import QTimer

        def snap():
            for i in range(w.tabs.count()):
                w.tabs.setCurrentIndex(i); app.processEvents()
                w.grab().save(os.environ["DUBSYNC_SCREENSHOT"].replace(".png", f"_{i}.png"))
            app.quit()
        QTimer.singleShot(900, snap)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
