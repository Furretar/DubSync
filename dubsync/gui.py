"""DubSync GUI: pick folders, sync episodes, inspect accuracy."""
import json
import os
import subprocess
import sys
import traceback

from PySide6.QtCore import Qt, QThread, Signal, QRectF, QPointF, QSettings
from PySide6.QtGui import QColor, QPainter, QPen, QBrush, QFont, QPalette, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QLineEdit, QPushButton, QFileDialog, QTableWidget, QTableWidgetItem, QHeaderView,
    QComboBox, QCheckBox, QTabWidget, QPlainTextEdit, QSplitter, QGroupBox, QAbstractItemView,
    QProgressBar, QMessageBox)

from .library import pair, ep_label
from .pipeline import Job, process, summary, PROJECT

TOL_MS = 50

# palette
BG = QColor("#1e2127")
PANEL = QColor("#262a31")
GRID = QColor("#3a3f48")
TEXT = QColor("#d7dae0")
MUTED = QColor("#8b919c")
JP = QColor("#5aa9e6")
DUB = QColor("#f2a65a")
OK = QColor("#6cc28a")
BAD = QColor("#e5636b")
WARN = QColor("#e8c55a")
SEG_COLORS = [QColor("#f2a65a"), QColor("#b48ead"), QColor("#88c0d0"), QColor("#a3be8c"),
              QColor("#ebcb8b"), QColor("#d08770"), QColor("#8fbcbb")]


def _mmss(t):
    t = max(0, t)
    return f"{int(t // 60)}:{int(t % 60):02d}"


# ---------------------------------------------------------------- plots
class TimelineView(QWidget):
    """Dub timeline (top) mapped onto the Japanese timeline (bottom)."""

    def __init__(self):
        super().__init__()
        self.report = None
        self.setMinimumHeight(170)

    def set_report(self, r):
        self.report = r
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), PANEL)
        r = self.report
        if not r or "mapping" not in r:
            p.setPen(MUTED)
            p.drawText(self.rect(), Qt.AlignCenter, "Select a synced episode to see its timeline")
            return
        m = r["mapping"]
        W, H = self.width(), self.height()
        L, R = 70, 20
        total = max(m["ref_duration"], m["dub_duration"]) or 1
        x = lambda t: L + (W - L - R) * t / total
        y_dub, y_ref, bh = 30, H - 55, 18
        p.setPen(TEXT)
        f = QFont(); f.setPointSize(9); p.setFont(f)
        p.drawText(8, y_dub + 13, "Dub")
        p.drawText(8, y_ref + 13, "Japanese")
        p.fillRect(QRectF(x(0), y_dub, x(m["dub_duration"]) - x(0), bh), GRID)
        p.fillRect(QRectF(x(0), y_ref, x(m["ref_duration"]) - x(0), bh), GRID)
        for i, s in enumerate(m["segments"]):
            c = SEG_COLORS[i % len(SEG_COLORS)]
            fill = QColor(c); fill.setAlpha(70)
            poly = QPolygonF([QPointF(x(s["dub_start"]), y_dub + bh), QPointF(x(s["dub_end"]), y_dub + bh),
                              QPointF(x(s["ref_end"]), y_ref), QPointF(x(s["ref_start"]), y_ref)])
            p.setPen(Qt.NoPen); p.setBrush(fill); p.drawPolygon(poly)
            p.fillRect(QRectF(x(s["dub_start"]), y_dub, max(1, x(s["dub_end"]) - x(s["dub_start"])), bh), c)
            p.fillRect(QRectF(x(s["ref_start"]), y_ref, max(1, x(s["ref_end"]) - x(s["ref_start"])), bh), c)
        # time axis
        p.setPen(MUTED)
        step = 120 if total > 900 else 60
        t = 0
        while t <= total:
            xx = x(t)
            p.drawLine(QPointF(xx, y_ref + bh + 2), QPointF(xx, y_ref + bh + 6))
            p.drawText(QRectF(xx - 25, y_ref + bh + 7, 50, 14), Qt.AlignCenter, _mmss(t))
            t += step
        p.setPen(TEXT)
        p.drawText(QRectF(L, 6, W - L - R, 18), Qt.AlignLeft,
                   f"speed ×{m['speed']:.6f} ({m['pitch_mode']}),  {len(m['segments'])} segments")
        rd = r.get("render", {})
        extra = []
        if "loudness_gain_db" in rd:
            extra.append(f"loudness {rd['loudness_dub_lufs']:.1f} → {rd['loudness_ref_lufs']:.1f} LUFS "
                         f"({rd['loudness_gain_db']:+.1f} dB)")
        gaps = rd.get("gap_fill") or []
        if gaps:
            extra.append(f"{len(gaps)} gaps filled ({sum(b - a for a, b, _ in gaps):.1f} s)")
        if extra:
            p.setPen(MUTED)
            p.drawText(QRectF(L, 6, W - L - R, 18), Qt.AlignRight, "  ·  ".join(extra))


class ResidualPlot(QWidget):
    """Residual offset per checked window, with the ±50 ms band."""

    def __init__(self, key="verify"):
        super().__init__()
        self.report = None
        self.key = key
        self.setMinimumHeight(170)

    def set_report(self, r):
        self.report = r
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), PANEL)
        r = self.report
        pts = []
        if r and self.key == "verify" and r.get("verify"):
            pts = [(c, l * 1000, ok) for c, l, s, ok in r["verify"]["curve"]]
            dur = r["mapping"]["ref_duration"]
            lim, unit, title = 100.0, "ms", "Audio: residual offset vs Japanese (independent check)"
        elif r and self.key == "subs" and r.get("subs", {}).get("offset_curve"):
            pts = [(c, o * 1000, True) for c, o in r["subs"]["offset_curve"]]
            dur = r["mapping"]["ref_duration"]
            lim = max(500.0, max(abs(v) for _, v, _ in pts) * 1.15)
            unit, title = "ms", "Subtitles: shift applied per line (Whisper check)"
        if not pts:
            p.setPen(MUTED)
            p.drawText(self.rect(), Qt.AlignCenter, "No data yet")
            return
        W, H = self.width(), self.height()
        L, R, T, B = 60, 20, 26, 26
        x = lambda t: L + (W - L - R) * t / max(dur, 1)
        y = lambda v: T + (H - T - B) * (0.5 - max(-lim, min(lim, v)) / (2 * lim))
        if self.key == "verify":
            band = QColor(OK); band.setAlpha(35)
            p.fillRect(QRectF(L, y(TOL_MS), W - L - R, y(-TOL_MS) - y(TOL_MS)), band)
        p.setPen(QPen(GRID, 1))
        for v in (-lim, -lim / 2, 0, lim / 2, lim):
            p.drawLine(QPointF(L, y(v)), QPointF(W - R, y(v)))
        f = QFont(); f.setPointSize(8); p.setFont(f)
        p.setPen(MUTED)
        for v in (-lim, 0, lim):
            p.drawText(QRectF(0, y(v) - 7, L - 6, 14), Qt.AlignRight | Qt.AlignVCenter, f"{v:+.0f}")
        step = 120 if dur > 900 else 60
        t = 0
        while t <= dur:
            p.drawText(QRectF(x(t) - 25, H - B + 4, 50, 14), Qt.AlignCenter, _mmss(t))
            t += step
        if self.key == "verify":
            for cut in r.get("cuts", []):
                col = BAD if cut["fail"] else MUTED
                p.setPen(QPen(col, 1, Qt.DashLine))
                p.drawLine(QPointF(x(cut["t"]), T), QPointF(x(cut["t"]), H - B))
        for c, v, ok in pts:
            if self.key == "verify":
                col = (OK if abs(v) <= TOL_MS else BAD) if ok else GRID
            else:
                col = DUB
            p.setPen(Qt.NoPen); p.setBrush(col)
            rad = 2.6 if ok else 1.8
            p.drawEllipse(QPointF(x(c), y(v)), rad, rad)
        p.setPen(TEXT)
        f.setPointSize(9); p.setFont(f)
        p.drawText(QRectF(L, 4, W - L - R, 18), Qt.AlignLeft, title)
        if self.key == "verify":
            v = r["verify"]
            if "median_ms" in v:
                txt = (f"median {v['median_ms']:.0f} ms · p95 {v['p95_ms']:.0f} ms · max {v['max_ms']:.0f} ms · "
                       f"{v['reliable']} windows checked")
                p.drawText(QRectF(L, 4, W - L - R, 18), Qt.AlignRight, txt)


# ---------------------------------------------------------------- worker
class Worker(QThread):
    progress = Signal(int, str, str)
    done = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(self, jobs):
        super().__init__()
        self.jobs = jobs  # list of (row, Job, force)
        self.stop_requested = False

    def run(self):
        for row, job, force in self.jobs:
            if self.stop_requested:
                break
            try:
                rep = process(job, lambda s, m, row=row: self.progress.emit(row, s, m), force=force)
                self.done.emit(row, rep)
            except Exception as ex:  # keep the batch going
                self.failed.emit(row, f"{ex}\n{traceback.format_exc()}")


# ---------------------------------------------------------------- main window
COLS = ["", "Ep", "Japanese", "Dub audio", "Subtitles", "Status", "Accuracy", "Segments"]


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DubSync — sync dub audio & subtitles to the Japanese release")
        self.resize(1280, 860)
        self.settings = QSettings("dubsync", "dubsync")
        self.rows = []
        self.reports = {}
        self.worker = None

        central = QWidget(); self.setCentralWidget(central)
        root = QVBoxLayout(central); root.setContentsMargins(12, 12, 12, 12); root.setSpacing(10)

        # sources
        src = QGroupBox("Sources"); g = QGridLayout(src)
        self.series = QLineEdit(self.settings.value("series", "One Piece"))
        self.paths = {}
        specs = [("ref", "Japanese release (video or audio)", True),
                 ("dub", "Dub audio", True),
                 ("sub", "Dub subtitles (optional)", False),
                 ("video", "Video to mux into (optional, defaults to Japanese files)", False),
                 ("out", "Output folder", True)]
        defaults = {"ref": f"{PROJECT}/media/jp", "dub": f"{PROJECT}/media/dub",
                    "sub": f"{PROJECT}/media/subs/One Piece", "video": f"{PROJECT}/media/video",
                    "out": f"{PROJECT}/output"}
        g.addWidget(QLabel("Series name"), 0, 0); g.addWidget(self.series, 0, 1, 1, 2)
        for i, (k, label, _) in enumerate(specs, start=1):
            e = QLineEdit(self.settings.value(f"path_{k}", defaults[k]))
            b = QPushButton("Browse…")
            b.clicked.connect(lambda _=False, e=e, label=label: self._browse(e, label))
            g.addWidget(QLabel(label), i, 0); g.addWidget(e, i, 1); g.addWidget(b, i, 2)
            self.paths[k] = e
        opts = QHBoxLayout()
        self.whisper = QComboBox(); self.whisper.addItems(["off", "base", "small", "medium"])
        self.whisper.setCurrentText(self.settings.value("whisper", "small"))
        self.gap = QComboBox(); self.gap.addItems(["Japanese audio", "Silence"])
        self.gap.setCurrentText(self.settings.value("gap", "Japanese audio"))
        self.mux = QCheckBox("Write MKV (video + synced dub + subtitles)")
        self.mux.setChecked(self.settings.value("mux", "true") == "true")
        scan = QPushButton("Scan folders"); scan.clicked.connect(self.scan)
        for w in (QLabel("Subtitle check (Whisper):"), self.whisper, QLabel("   Fill gaps with:"), self.gap,
                  QLabel("   "), self.mux):
            opts.addWidget(w)
        opts.addStretch(1); opts.addWidget(scan)
        g.addLayout(opts, len(specs) + 1, 0, 1, 3)
        g.setColumnStretch(1, 1)
        root.addWidget(src)

        # table + actions
        split = QSplitter(Qt.Vertical)
        top = QWidget(); tv = QVBoxLayout(top); tv.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        for c in range(len(COLS)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        for c in (2, 3, 4):
            hh.setSectionResizeMode(c, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.show_selected)
        tv.addWidget(self.table)
        act = QHBoxLayout()
        self.btn_sel = QPushButton("Sync checked"); self.btn_sel.clicked.connect(lambda: self.start(False))
        self.btn_all = QPushButton("Sync all"); self.btn_all.clicked.connect(lambda: self.start(True))
        self.force = QCheckBox("Redo already-synced episodes")
        self.btn_stop = QPushButton("Stop after current"); self.btn_stop.clicked.connect(self.stop)
        self.btn_stop.setEnabled(False)
        self.btn_open = QPushButton("Open output folder"); self.btn_open.clicked.connect(self.open_out)
        self.bar = QProgressBar(); self.bar.setTextVisible(True); self.bar.setFormat("%v / %m episodes")
        self.stage = QLabel("")
        self.stage.setStyleSheet(f"color: {MUTED.name()}")
        for w in (self.btn_sel, self.btn_all, self.force, self.btn_stop):
            act.addWidget(w)
        act.addWidget(self.stage, 1)
        act.addWidget(self.bar)
        act.addWidget(self.btn_open)
        tv.addLayout(act)
        split.addWidget(top)

        self.tabs = QTabWidget()
        self.timeline = TimelineView()
        self.resid = ResidualPlot("verify")
        self.subplot = ResidualPlot("subs")
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.tabs.addTab(self.timeline, "Timeline")
        self.tabs.addTab(self.resid, "Audio accuracy")
        self.tabs.addTab(self.subplot, "Subtitles")
        self.tabs.addTab(self.log, "Log")
        split.addWidget(self.tabs)
        split.setSizes([430, 300])
        root.addWidget(split, 1)
        self.scan()

    # ---- helpers
    def _browse(self, edit, label):
        d = QFileDialog.getExistingDirectory(self, label, edit.text() or os.path.expanduser("~"))
        if d:
            edit.setText(d)
            self.scan()

    def _name(self, ep):
        return f"{self.series.text().strip() or 'Episode'} - {ep_label(ep)}"

    def _save_settings(self):
        self.settings.setValue("series", self.series.text())
        for k, e in self.paths.items():
            self.settings.setValue(f"path_{k}", e.text())
        self.settings.setValue("whisper", self.whisper.currentText())
        self.settings.setValue("gap", self.gap.currentText())
        self.settings.setValue("mux", "true" if self.mux.isChecked() else "false")

    def scan(self):
        P = {k: e.text().strip() for k, e in self.paths.items()}
        self.rows = pair(P["ref"], P["dub"], P["sub"], P["video"] or None)
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            chk = QTableWidgetItem(); chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Unchecked)
            self.table.setItem(i, 0, chk)
            self.table.setItem(i, 1, QTableWidgetItem(ep_label(r["ep"])))
            for c, k in ((2, "ref"), (3, "dub"), (4, "sub")):
                it = QTableWidgetItem(os.path.basename(r[k]) if r[k] else "— missing —")
                if not r[k]:
                    it.setForeground(BAD if k != "sub" else MUTED)
                it.setToolTip(r[k])
                self.table.setItem(i, c, it)
            rp = os.path.join(PROJECT, "work", self._name(r["ep"]), "report.json")
            if os.path.exists(rp):
                try:
                    self.reports[i] = json.load(open(rp, encoding="utf-8"))
                    self._show_status(i, self.reports[i])
                except Exception:
                    self._set(i, 5, "ready")
            else:
                self._set(i, 5, "ready" if r["ref"] and r["dub"] else "incomplete", MUTED)
                self._set(i, 6, ""); self._set(i, 7, "")
        self._save_settings()

    def _set(self, row, col, text, color=None):
        it = QTableWidgetItem(text)
        if color is not None:
            it.setForeground(color)
        self.table.setItem(row, col, it)

    def _show_status(self, row, rep):
        v = rep.get("verify", {})
        if "max_ms" in v:
            good = rep.get("ok", v.get("over_50ms", 1) == 0)
            self._set(row, 5, "synced ✓" if good else "check ⚠", OK if good else WARN)
            self._set(row, 6, f"p95 {v['p95_ms']:.0f} ms · max {v['max_ms']:.0f} ms", OK if good else WARN)
        else:
            self._set(row, 5, "synced (unverified)", WARN)
        self._set(row, 7, str(len(rep.get("mapping", {}).get("segments", []))))

    def show_selected(self):
        rows = sorted({i.row() for i in self.table.selectedItems()})
        if not rows:
            return
        rep = self.reports.get(rows[0])
        self.timeline.set_report(rep)
        self.resid.set_report(rep)
        self.subplot.set_report(rep)

    # ---- running
    def start(self, all_rows):
        if self.worker and self.worker.isRunning():
            return
        self._save_settings()
        P = {k: e.text().strip() for k, e in self.paths.items()}
        jobs = []
        for i, r in enumerate(self.rows):
            checked = self.table.item(i, 0).checkState() == Qt.Checked
            if not (all_rows or checked) or not (r["ref"] and r["dub"]):
                continue
            if i in self.reports and not self.force.isChecked():
                continue
            wm = self.whisper.currentText()
            job = Job(self._name(r["ep"]), ref=r["ref"], dub=r["dub"], sub=r["sub"],
                      video=r["video"], out_dir=P["out"],
                      gap_fill="ref" if self.gap.currentIndex() == 0 else "silence",
                      whisper_model=wm if wm != "off" else "small", use_whisper=wm != "off",
                      mux=self.mux.isChecked())
            jobs.append((i, job, self.force.isChecked()))
            self._set(i, 5, "queued", MUTED)
        if not jobs:
            QMessageBox.information(self, "DubSync", "Nothing to do: tick episodes, or enable "
                                    "“Redo already-synced episodes”.")
            return
        self.bar.setMaximum(len(jobs)); self.bar.setValue(0)
        self.worker = Worker(jobs)
        self.worker.progress.connect(self.on_progress)
        self.worker.done.connect(self.on_done)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.on_finished)
        for b in (self.btn_sel, self.btn_all):
            b.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.worker.start()

    def stop(self):
        if self.worker:
            self.worker.stop_requested = True
            self.btn_stop.setEnabled(False)
            self.stage.setText("stopping after the current episode…")

    def on_progress(self, row, stage, msg):
        self._set(row, 5, stage + "…", JP)
        self.stage.setText(f"{ep_label(self.rows[row]['ep'])}: {msg}")
        if not msg.startswith(("speed ", "whisper ")):
            self.log.appendPlainText(f"[{ep_label(self.rows[row]['ep'])}] {stage}: {msg}")

    def on_done(self, row, rep):
        self.reports[row] = rep
        self._show_status(row, rep)
        self.bar.setValue(self.bar.value() + 1)
        self.log.appendPlainText(f"[{ep_label(self.rows[row]['ep'])}] ✓ {summary(rep)}")
        sel = sorted({i.row() for i in self.table.selectedItems()})
        if not sel or sel[0] == row:
            self.table.selectRow(row)
            self.show_selected()

    def on_failed(self, row, err):
        self._set(row, 5, "failed ✗", BAD)
        self.bar.setValue(self.bar.value() + 1)
        self.log.appendPlainText(f"[{ep_label(self.rows[row]['ep'])}] ✗ {err}")

    def on_finished(self):
        for b in (self.btn_sel, self.btn_all):
            b.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.stage.setText("idle")

    def open_out(self):
        d = self.paths["out"].text()
        os.makedirs(d, exist_ok=True)
        subprocess.Popen(["xdg-open", d])


def dark(app):
    app.setStyle("Fusion")
    pal = QPalette()
    for role, c in [(QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, PANEL),
                    (QPalette.AlternateBase, QColor("#2b3038")), (QPalette.Text, TEXT),
                    (QPalette.Button, QColor("#2f343d")), (QPalette.ButtonText, TEXT),
                    (QPalette.Highlight, QColor("#3d6fa3")), (QPalette.HighlightedText, QColor("white")),
                    (QPalette.ToolTipBase, PANEL), (QPalette.ToolTipText, TEXT),
                    (QPalette.PlaceholderText, MUTED)]:
        pal.setColor(role, c)
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, MUTED)
    pal.setColor(QPalette.Disabled, QPalette.Text, MUTED)
    app.setPalette(pal)
    app.setStyleSheet("""
        QGroupBox { border: 1px solid #3a3f48; border-radius: 6px; margin-top: 10px; padding-top: 8px; }
        QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #8b919c; }
        QPushButton { padding: 5px 12px; border-radius: 4px; border: 1px solid #3f4550; }
        QPushButton:hover { background: #363c46; }
        QLineEdit, QComboBox { padding: 3px 6px; border: 1px solid #3f4550; border-radius: 4px; }
        QTableWidget { gridline-color: #333842; border: 1px solid #3a3f48; }
        QHeaderView::section { background: #2b3038; color: #a9aeb8; border: none; padding: 4px; }
        QTabWidget::pane { border: 1px solid #3a3f48; }
        QProgressBar { border: 1px solid #3f4550; border-radius: 4px; text-align: center; min-width: 160px; }
        QProgressBar::chunk { background: #3d6fa3; }
    """)


def main():
    app = QApplication(sys.argv)
    dark(app)
    w = Main()
    w.show()
    if os.environ.get("DUBSYNC_SCREENSHOT"):
        from PySide6.QtCore import QTimer

        def snap():
            if w.table.rowCount():
                w.table.selectRow(0)
                w.show_selected()
            idx = int(os.environ.get("DUBSYNC_TAB", "0"))
            w.tabs.setCurrentIndex(idx)
            app.processEvents()
            w.grab().save(os.environ["DUBSYNC_SCREENSHOT"])
            app.quit()
        QTimer.singleShot(800, snap)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
